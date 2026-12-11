"""
Parking Map - Interactive street parking-rule visualization.
"""

from contextlib import asynccontextmanager
import hashlib
import json
import logging
import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Literal

from destinations import search_destinations
from street_names import normalize_street_name as _normalize_street_name
from visitor_parking import (
    BROOKLINE_OVERNIGHT,
    boston_options,
    boston_pay_policy_schedule,
    boston_tow_away_closures,
    brookline_limit_warning,
    brookline_options,
    cambridge_options,
    facility_options,
    medford_permit_schedule,
    medford_sunday_options,
    medford_sunday_rule,
    meter_schedule,
    parse_max_minutes,
    revere_options,
    somerville_options,
)

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

APP_VERSION = "2026-12-06-no-permit-default-v1"

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"


def _compute_static_version() -> str:
    """Hash static assets so immutable cache headers automatically bust on edits."""
    digest = hashlib.sha256()
    for path in sorted(STATIC_DIR.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(STATIC_DIR)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


STATIC_VERSION = _compute_static_version()


def _warm_caches_background() -> None:
    try:
        _visitor_options()
        _map_street_features_indexed()
    except Exception:
        logging.getLogger(__name__).exception("Parking data warmup failed")


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    if os.getenv("PARKINGMAP_SKIP_WARMUP") != "1":
        threading.Thread(target=_warm_caches_background, daemon=True).start()
    yield


app = FastAPI(title="Parking Map", lifespan=_lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1_000, compresslevel=6)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)

# Cache for street data
_streets_cache = None
_parking_rules_cache = None
_medford_streets_cache = None
_medford_rules_cache = None
_medford_segment_rules_cache = None
_cambridge_streets_cache = None
_cambridge_rules_cache = None
_cambridge_meter_spaces_cache = None
_cambridge_accessible_spaces_cache = None
_brookline_streets_cache = None
_brookline_rules_cache = None
_brookline_meters_cache = None
_brookline_accessible_spaces_cache = None
_boston_streets_cache = None
_boston_rules_cache = None
_boston_meters_cache = None
_boston_sweeping_cache = None
_revere_streets_cache = None
_public_parking_facilities_cache = None
_imagery_index_cache = None
_imagery_detection_cache = None
_imagery_reference_signs_cache = None
_imagery_reference_matches_cache = None
_enriched_streets_cache = None
_stats_cache = None
PARKING_RULES_PATH = DATA_DIR / "parking_rules_by_street.json"
MEDFORD_STREETS_PATH = DATA_DIR / "processed" / "medford" / "streets.geojson"
MEDFORD_RULES_PATH = (
    DATA_DIR / "processed" / "medford" / "resident_permit_parking_rules.json"
)
MEDFORD_SEGMENT_RULES_PATH = (
    DATA_DIR / "processed" / "medford" / "segment_parking_evidence.json"
)
CAMBRIDGE_STREETS_PATH = DATA_DIR / "processed" / "cambridge" / "streets.geojson"
CAMBRIDGE_RULES_PATH = DATA_DIR / "processed" / "cambridge" / "parking_rules.json"
CAMBRIDGE_METER_SPACES_PATH = (
    DATA_DIR / "processed" / "cambridge" / "metered_spaces.geojson"
)
CAMBRIDGE_ACCESSIBLE_SPACES_PATH = (
    DATA_DIR / "processed" / "cambridge" / "accessible_spaces.geojson"
)
BROOKLINE_STREETS_PATH = DATA_DIR / "processed" / "brookline" / "streets.geojson"
BROOKLINE_RULES_PATH = DATA_DIR / "processed" / "brookline" / "parking_rules.json"
BROOKLINE_METERS_PATH = DATA_DIR / "processed" / "brookline" / "meters.geojson"
BROOKLINE_ACCESSIBLE_SPACES_PATH = (
    DATA_DIR / "processed" / "brookline" / "accessible_spaces.geojson"
)
BOSTON_STREETS_PATH = DATA_DIR / "processed" / "boston" / "streets.geojson"
BOSTON_RULES_PATH = DATA_DIR / "processed" / "boston" / "parking_rules.json"
BOSTON_METERS_PATH = DATA_DIR / "processed" / "boston" / "meters.geojson"
BOSTON_SWEEPING_PATH = DATA_DIR / "processed" / "boston" / "street_sweeping.json"
REVERE_STREETS_PATH = DATA_DIR / "processed" / "revere" / "streets.geojson"
PUBLIC_PARKING_FACILITIES_PATH = (
    DATA_DIR / "processed" / "public_parking_facilities.geojson"
)
IMAGERY_INDEX_PATH = DATA_DIR / "processed" / "imagery" / "street_imagery_index.geojson"
IMAGERY_DETECTIONS_PATH = (
    DATA_DIR / "processed" / "imagery" / "parking_image_evidence.geojson"
)
IMAGERY_REFERENCE_SIGNS_PATH = (
    DATA_DIR / "processed" / "imagery" / "mapillary_parking_sign_features.geojson"
)
IMAGERY_REFERENCE_MATCHES_PATH = (
    DATA_DIR / "processed" / "imagery" / "reference_matched_detections.geojson"
)
SOMERVILLE_RULE_SOURCE_URL = "https://s3.amazonaws.com/somervillema-live/s3fs-public/traffic-commission-rules-regulations.pdf"
SOMERVILLE_STREET_SOURCE_URL = "https://data.somervillema.gov/"
MEDFORD_RULE_SOURCE_URL = "https://www.medfordma.org/fs/resource-manager/view/c2132e77-d61f-40b1-9aa8-1add88772e3d"
MEDFORD_OWNERSHIP_SOURCE_URL = "https://www.medfordma.org/fs/resource-manager/view/3f8a4be0-0e79-46b8-9c72-c7241deab7db"
MEDFORD_STREET_SOURCE_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "MassDOTRoads_gdb/FeatureServer/0"
)
CAMBRIDGE_PARKING_SOURCE_URL = (
    "https://github.com/cambridgegis/cambridgegis_data/tree/main/Traffic"
)
BROOKLINE_PARKING_SOURCE_URL = "https://www.brooklinema.gov/170/Parking"
BOSTON_PARKING_SOURCE_URL = (
    "https://www.boston.gov/departments/parking-clerk/how-use-parking-meters"
)
BOSTON_SWEEPING_SOURCE_URL = (
    "https://www.boston.gov/departments/public-works/street-cleaning-boston"
)
REVERE_PARKING_SOURCE_URL = (
    "https://www.revere.org/departments/parking-clerk/residential-parking"
)


@app.middleware("http")
async def add_response_headers(request: Request, call_next):
    """Add baseline browser security and cache headers."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Permissions-Policy"] = (
        "camera=(), geolocation=(self), microphone=(), payment=()"
    )
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    ):
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' https://static.cloudflareinsights.com; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob: https://tile.openstreetmap.org "
        "https://server.arcgisonline.com; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    )
    if response.status_code >= 400 or request.url.path in {"/api/health", "/api/version"}:
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = (
            "public, max-age=300, stale-while-revalidate=3600"
        )
    elif request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response.headers["Cache-Control"] = "no-cache"
    return response


def _json_response(content: object) -> JSONResponse:
    return JSONResponse(content=content)


def _encoded_json_response(content: bytes) -> Response:
    """Return a pre-serialized JSON document without re-encoding large datasets."""
    return Response(content=content, media_type="application/json")


def _encode_json(content: object) -> bytes:
    return json.dumps(
        content,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


@lru_cache(maxsize=None)
def _generated_at(path: Path) -> str:
    """Read a generated timestamp once for source provenance in the UI."""
    if not path.exists():
        return ""
    content = json.loads(path.read_text())
    return str(
        content.get("generated_at_utc")
        or (content.get("properties") or {}).get("generated_at_utc")
        or ""
    )


@lru_cache(maxsize=None)
def _source_date_label(path: Path) -> str:
    """Return the official municipal source edition or fetch date, not just build time."""
    if not path.exists():
        return ""
    content = json.loads(path.read_text())
    source = content.get("source") or {}
    if source.get("edition"):
        return f"{source['edition']} edition"
    if source.get("last_modified"):
        return str(source["last_modified"])
    if source.get("downloaded_at_utc"):
        return str(source["downloaded_at_utc"])
    sources = content.get("sources") or {}
    for key in ("metered_spaces", "street_centerlines"):
        item = sources.get(key) or {}
        if item.get("last_modified"):
            return str(item["last_modified"])
        if item.get("fetched_at_utc"):
            return str(item["fetched_at_utc"])
    return _generated_at(path)


def _classify_parking_access(properties: dict, rules: dict) -> tuple[str, str]:
    ownership_raw = properties.get("OWNERSHIP")
    ownership = str(ownership_raw or "").strip().lower()
    street_name = _normalize_street_name(properties.get("STNAME"))
    street_rule = rules.get(street_name, {})
    has_metered_segment = bool(street_rule.get("has_metered_segment"))
    has_time_limited_segment = bool(street_rule.get("has_time_limited_segment"))
    meter_count = street_rule.get("meter_count_estimate")

    if ownership == "public":
        if has_metered_segment:
            if meter_count is not None:
                return (
                    "permit_with_metered_segments",
                    f"Resident permit required by default; this street has metered segments (~{meter_count} meter spaces listed).",
                )
            return (
                "permit_with_metered_segments",
                "Resident permit required by default; this street has metered segments.",
            )
        if has_time_limited_segment:
            return (
                "permit_with_time_limited_segments",
                "Resident permit required by default; this street has time-limited parking segments.",
            )
        return (
            "resident_permit_required",
            "Resident permit required unless otherwise posted.",
        )

    if ownership == "private":
        return (
            "private_rules_apply",
            "Private street; parking rules are set by owner/signage.",
        )
    return "unknown", "Parking access could not be determined from available data."


def _classify_medford_parking_access(properties: dict, rules: dict) -> tuple[str, str]:
    ownership = str(properties.get("OWNERSHIP") or "").strip().lower()
    if ownership == "private":
        return (
            "private_rules_apply",
            "Private street; parking rules are set by owner/signage.",
        )

    street_key = _normalize_street_name(properties.get("STNAME"))
    rows = rules.get(street_key, [])
    if not rows:
        return (
            "unknown",
            "No Medford resident-permit row matched this street in the current seed data; other posted rules may apply.",
        )

    rows = [row for row in rows if row.get("permit_type") and row.get("scope") != "unresolved"]
    if not rows:
        return "unknown", "The source row has no confirmed permit type. Check the posted signs."

    partial_rows = [
        row for row in rows if row.get("scope") == "partial_or_segment_specific"
    ]
    full_rows = [row for row in rows if row.get("scope") == "likely_full_street"]
    time_window_rows = [
        row for row in rows if row.get("scope") == "street_level_time_window"
    ]
    permit_types = sorted(
        {row.get("permit_type") for row in rows if row.get("permit_type")}
    )
    permit_text = ", ".join(permit_types) if permit_types else "Resident"

    if partial_rows and not full_rows:
        return (
            "resident_permit_segment_rules_known",
            (
                f"Medford resident-permit source has {len(rows)} row(s) for this street, "
                f"including {len(partial_rows)} partial/segment-specific row(s). "
                "Do not treat the whole street as one parking status yet."
            ),
        )

    if time_window_rows and not full_rows:
        return (
            "resident_permit_time_restricted",
            (
                "Medford documents a resident-permit restriction with scheduled hours "
                "for this street. Check the listed restriction and posted signs."
            ),
        )

    return (
        "resident_permit_required",
        f"Medford resident-permit source lists this as {permit_text} permit parking. Confirm posted signs.",
    )


def _classify_cambridge_parking_access(
    properties: dict, rules: dict
) -> tuple[str, str]:
    ownership = str(properties.get("OWNERSHIP") or "").strip().lower()
    if ownership == "private":
        return (
            "private_rules_apply",
            "Private street; parking rules are set by owner/signage.",
        )

    segment_key = properties.get("CAMBRIDGE_SEGMENT_ID") or _normalize_street_name(properties.get("STNAME"))
    rule = rules.get(segment_key, {})
    active_meter_count = int(rule.get("active_meter_count_estimate") or 0)
    total_meter_count = int(rule.get("meter_count_estimate") or 0)
    accessible_count = int(rule.get("accessible_space_count") or 0)

    if active_meter_count > 0:
        return (
            "unknown",
            (
                "Curb-level parking rules are not mapped for this street. Cambridge GIS "
                f"shows {active_meter_count} active meter space(s) matched to this segment; use the exact "
                "meter-space overlay and posted signs rather than treating the whole street as metered."
            ),
        )
    if total_meter_count > 0:
        return (
            "unknown",
            (
                "Curb-level parking rules are not mapped for this street. Cambridge GIS "
                f"shows {total_meter_count} inactive, removed, or proposed meter space(s) "
                "nearby and no active meters; this is historical point evidence only."
            ),
        )
    if accessible_count > 0:
        return (
            "unknown",
            (
                "Curb-level parking rules are not mapped for this street. Cambridge GIS "
                f"lists {accessible_count} public accessible parking space(s) nearby; use "
                "the exact accessible-space overlay and posted signs."
            ),
        )
    return (
        "unknown",
        "Curb-level parking rules are not mapped for this Cambridge street. No meter or "
        "accessible-space record matched it; posted rules may still apply.",
    )


def _cambridge_evidence_category(rule: dict) -> str:
    active_meter_count = int(rule.get("active_meter_count_estimate") or 0)
    total_meter_count = int(rule.get("meter_count_estimate") or 0)
    accessible_count = int(rule.get("accessible_space_count") or 0)
    if active_meter_count > 0:
        return "active_meter_spaces_nearby"
    if total_meter_count > 0:
        return "inactive_meter_spaces_nearby"
    if accessible_count > 0:
        return "accessible_spaces_nearby"
    return "none"


def _parking_display_status(access: str) -> str:
    """Map only segment-safe conclusions to a driver-facing street state.

    Somerville meter/time-limit records are street-name evidence for partial
    exceptions. They must not recolor every centerline segment as open or metered.
    Exact meter polygons remain a separate blue evidence layer.
    """
    if access in {
        "permit_with_metered_segments",
        "permit_with_time_limited_segments",
        "resident_permit_required",
        "resident_permit_time_restricted",
        "private_rules_apply",
    }:
        return "restricted"
    return "unknown"


def _somerville_parking_display_status(access: str) -> str:
    """Keep a citywide policy from masquerading as curb-level geometry.

    Somerville's resident-permit baseline applies to City-controlled public
    streets unless otherwise posted. The current rules locate many exceptions
    only by street name, so public centerlines remain neutral until those curb
    extents are mapped. Private-street ownership is safe to warn about on the
    full centerline.
    """
    if access == "private_rules_apply":
        return "restricted"
    return "unknown"


def _format_count_values(values: list[dict], limit: int = 3) -> str:
    parts = []
    for item in values[:limit]:
        value = item.get("value")
        count = item.get("count")
        if value and count:
            parts.append(f"{value} ({count})")
    return " | ".join(parts)


def _format_distance_summary(summary: dict | None) -> str:
    if not summary:
        return ""
    median = summary.get("median")
    p95 = summary.get("p95")
    maximum = summary.get("max")
    if median is None or p95 is None or maximum is None:
        return ""
    return f"median {median} m | p95 {p95} m | max {maximum} m"


def load_streets():
    """Load and cache the streets GeoJSON data."""
    global _streets_cache
    if _streets_cache is None:
        streets_file = DATA_DIR / "streets.geojson"
        if streets_file.exists():
            with open(streets_file) as f:
                _streets_cache = json.load(f)
        else:
            _streets_cache = {"type": "FeatureCollection", "features": []}
    return _streets_cache


def load_medford_streets():
    """Load and cache Medford street GeoJSON data."""
    global _medford_streets_cache
    if _medford_streets_cache is None:
        if MEDFORD_STREETS_PATH.exists():
            _medford_streets_cache = json.loads(MEDFORD_STREETS_PATH.read_text())
        else:
            _medford_streets_cache = {"type": "FeatureCollection", "features": []}
    return _medford_streets_cache


def load_cambridge_streets():
    """Load and cache Cambridge street GeoJSON data."""
    global _cambridge_streets_cache
    if _cambridge_streets_cache is None:
        if CAMBRIDGE_STREETS_PATH.exists():
            _cambridge_streets_cache = json.loads(CAMBRIDGE_STREETS_PATH.read_text())
        else:
            _cambridge_streets_cache = {"type": "FeatureCollection", "features": []}
    return _cambridge_streets_cache


def load_cambridge_meter_spaces():
    """Load and cache Cambridge metered-space evidence geometry."""
    global _cambridge_meter_spaces_cache
    if _cambridge_meter_spaces_cache is None:
        if CAMBRIDGE_METER_SPACES_PATH.exists():
            meters = json.loads(CAMBRIDGE_METER_SPACES_PATH.read_text())
            for feature in meters["features"]:
                props = feature["properties"]
                props["PAYMENT_SCHEDULE"] = meter_schedule(props.get("OPERATION_HOURS"))
                props["MAX_MINUTES"] = parse_max_minutes(props.get("MAX_TIME"))
            _cambridge_meter_spaces_cache = meters
        else:
            _cambridge_meter_spaces_cache = {
                "type": "FeatureCollection",
                "features": [],
            }
    return _cambridge_meter_spaces_cache


def load_cambridge_accessible_spaces():
    """Load and cache Cambridge accessible-space evidence geometry."""
    global _cambridge_accessible_spaces_cache
    if _cambridge_accessible_spaces_cache is None:
        if CAMBRIDGE_ACCESSIBLE_SPACES_PATH.exists():
            _cambridge_accessible_spaces_cache = json.loads(
                CAMBRIDGE_ACCESSIBLE_SPACES_PATH.read_text()
            )
        else:
            _cambridge_accessible_spaces_cache = {
                "type": "FeatureCollection",
                "features": [],
            }
    return _cambridge_accessible_spaces_cache


def load_public_parking_facilities():
    """Load and cache normalized public lot and garage point features."""
    global _public_parking_facilities_cache
    if _public_parking_facilities_cache is None:
        if PUBLIC_PARKING_FACILITIES_PATH.exists():
            _public_parking_facilities_cache = json.loads(
                PUBLIC_PARKING_FACILITIES_PATH.read_text()
            )
        else:
            _public_parking_facilities_cache = {
                "type": "FeatureCollection",
                "features": [],
            }
    return _public_parking_facilities_cache


def load_imagery_index():
    """Load and cache street-level imagery metadata evidence."""
    global _imagery_index_cache
    if _imagery_index_cache is None:
        if IMAGERY_INDEX_PATH.exists():
            _imagery_index_cache = json.loads(IMAGERY_INDEX_PATH.read_text())
        else:
            _imagery_index_cache = {"type": "FeatureCollection", "features": []}
    return _imagery_index_cache


def load_imagery_detections():
    """Load and cache image-derived parking evidence detections."""
    global _imagery_detection_cache
    if _imagery_detection_cache is None:
        if IMAGERY_DETECTIONS_PATH.exists():
            _imagery_detection_cache = json.loads(IMAGERY_DETECTIONS_PATH.read_text())
        else:
            _imagery_detection_cache = {"type": "FeatureCollection", "features": []}
    return _imagery_detection_cache


def load_imagery_reference_signs():
    """Load and cache Mapillary parking-sign reference features."""
    global _imagery_reference_signs_cache
    if _imagery_reference_signs_cache is None:
        if IMAGERY_REFERENCE_SIGNS_PATH.exists():
            _imagery_reference_signs_cache = json.loads(
                IMAGERY_REFERENCE_SIGNS_PATH.read_text()
            )
        else:
            _imagery_reference_signs_cache = {
                "type": "FeatureCollection",
                "features": [],
            }
    return _imagery_reference_signs_cache


def load_imagery_reference_matches():
    """Load and cache detections matched to Mapillary parking-sign reference features."""
    global _imagery_reference_matches_cache
    if _imagery_reference_matches_cache is None:
        if IMAGERY_REFERENCE_MATCHES_PATH.exists():
            _imagery_reference_matches_cache = json.loads(
                IMAGERY_REFERENCE_MATCHES_PATH.read_text()
            )
        else:
            _imagery_reference_matches_cache = {
                "type": "FeatureCollection",
                "features": [],
            }
    return _imagery_reference_matches_cache


def load_parking_rules():
    """Load and cache per-street rules derived from Schedule D/F parsing."""
    global _parking_rules_cache
    if _parking_rules_cache is None:
        if PARKING_RULES_PATH.exists():
            content = json.loads(PARKING_RULES_PATH.read_text())
            _parking_rules_cache = content.get("streets", {})
        else:
            _parking_rules_cache = {}
    return _parking_rules_cache


def load_medford_rules():
    """Load and cache Medford resident-permit rows keyed by normalized street name."""
    global _medford_rules_cache
    if _medford_rules_cache is None:
        if not MEDFORD_RULES_PATH.exists():
            _medford_rules_cache = {}
        else:
            content = json.loads(MEDFORD_RULES_PATH.read_text())
            rows_by_street = {}
            for row in content.get("rows", []):
                key = _normalize_street_name(row.get("street_name"))
                if key:
                    rows_by_street.setdefault(key, []).append(row)
            _medford_rules_cache = rows_by_street
    return _medford_rules_cache


def load_medford_segment_rules():
    """Load and cache Medford segment-level parking evidence keyed by MassDOT object ID."""
    global _medford_segment_rules_cache
    if _medford_segment_rules_cache is None:
        if not MEDFORD_SEGMENT_RULES_PATH.exists():
            _medford_segment_rules_cache = {}
        else:
            content = json.loads(MEDFORD_SEGMENT_RULES_PATH.read_text())
            _medford_segment_rules_cache = {
                str(key): value for key, value in content.get("segments", {}).items()
            }
    return _medford_segment_rules_cache


def load_cambridge_rules():
    """Load segment evidence only. Older street totals cannot locate a space."""
    global _cambridge_rules_cache
    if _cambridge_rules_cache is None:
        if not CAMBRIDGE_RULES_PATH.exists():
            _cambridge_rules_cache = {}
        else:
            content = json.loads(CAMBRIDGE_RULES_PATH.read_text())
            _cambridge_rules_cache = content.get("segments", {})
    return _cambridge_rules_cache


def load_brookline_streets():
    global _brookline_streets_cache
    if _brookline_streets_cache is None:
        if BROOKLINE_STREETS_PATH.exists():
            _brookline_streets_cache = json.loads(BROOKLINE_STREETS_PATH.read_text())
        else:
            _brookline_streets_cache = {"type": "FeatureCollection", "features": []}
    return _brookline_streets_cache


def load_brookline_rules():
    global _brookline_rules_cache
    if _brookline_rules_cache is None:
        if BROOKLINE_RULES_PATH.exists():
            _brookline_rules_cache = json.loads(BROOKLINE_RULES_PATH.read_text()).get("segments", {})
        else:
            _brookline_rules_cache = {}
    return _brookline_rules_cache


def load_brookline_meters():
    global _brookline_meters_cache
    if _brookline_meters_cache is None:
        if BROOKLINE_METERS_PATH.exists():
            meters = json.loads(BROOKLINE_METERS_PATH.read_text())
            for feature in meters["features"]:
                props = feature["properties"]
                props["PAYMENT_SCHEDULE"] = meter_schedule(props.get("OPERATION_HOURS"))
                props["LIMIT_WARNING"] = brookline_limit_warning(props)
                props["MAX_MINUTES"] = None if props["LIMIT_WARNING"] else parse_max_minutes(props.get("MAX_TIME"))
                props["PERMIT_WINDOW"] = BROOKLINE_OVERNIGHT
            _brookline_meters_cache = meters
        else:
            _brookline_meters_cache = {"type": "FeatureCollection", "features": []}
    return _brookline_meters_cache


def load_brookline_accessible_spaces():
    global _brookline_accessible_spaces_cache
    if _brookline_accessible_spaces_cache is None:
        if BROOKLINE_ACCESSIBLE_SPACES_PATH.exists():
            _brookline_accessible_spaces_cache = json.loads(
                BROOKLINE_ACCESSIBLE_SPACES_PATH.read_text()
            )
        else:
            _brookline_accessible_spaces_cache = {"type": "FeatureCollection", "features": []}
    return _brookline_accessible_spaces_cache


def load_boston_streets():
    global _boston_streets_cache
    if _boston_streets_cache is None:
        if BOSTON_STREETS_PATH.exists():
            _boston_streets_cache = json.loads(BOSTON_STREETS_PATH.read_text())
        else:
            _boston_streets_cache = {"type": "FeatureCollection", "features": []}
    return _boston_streets_cache


def load_boston_rules():
    global _boston_rules_cache
    if _boston_rules_cache is None:
        if BOSTON_RULES_PATH.exists():
            _boston_rules_cache = json.loads(BOSTON_RULES_PATH.read_text()).get("segments", {})
        else:
            _boston_rules_cache = {}
    return _boston_rules_cache


def load_boston_meters():
    global _boston_meters_cache
    if _boston_meters_cache is None:
        if BOSTON_METERS_PATH.exists():
            meters = json.loads(BOSTON_METERS_PATH.read_text())
            for feature in meters["features"]:
                props = feature["properties"]
                sched, max_m, free_sun = boston_pay_policy_schedule(props.get("PAY_POLICY"))
                props["PAYMENT_SCHEDULE"] = sched
                props["MAX_MINUTES"] = max_m
                props["CLOSURES"] = boston_tow_away_closures(props.get("TOW_AWAY"))
                props["FREE_SUNDAY"] = free_sun
            _boston_meters_cache = meters
        else:
            _boston_meters_cache = {"type": "FeatureCollection", "features": []}
    return _boston_meters_cache


def load_boston_street_sweeping():
    global _boston_sweeping_cache
    if _boston_sweeping_cache is None:
        if BOSTON_SWEEPING_PATH.exists():
            _boston_sweeping_cache = json.loads(BOSTON_SWEEPING_PATH.read_text()).get("streets", {})
        else:
            _boston_sweeping_cache = {}
    return _boston_sweeping_cache


def load_revere_streets():
    global _revere_streets_cache
    if _revere_streets_cache is None:
        if REVERE_STREETS_PATH.exists():
            _revere_streets_cache = json.loads(REVERE_STREETS_PATH.read_text())
        else:
            _revere_streets_cache = {"type": "FeatureCollection", "features": []}
    return _revere_streets_cache


def get_enriched_streets():
    global _enriched_streets_cache
    if _enriched_streets_cache is not None:
        return _enriched_streets_cache

    streets = load_streets()
    rules = load_parking_rules()

    features = []
    for feature in streets.get("features", []):
        props = dict(feature.get("properties", {}))
        props["MUNICIPALITY"] = "Somerville"
        props["DATA_SOURCE"] = props.get("DATA_SOURCE") or "somerville_streets_geojson"
        ownership = str(props.get("OWNERSHIP") or "").strip().lower()
        street_key = _normalize_street_name(props.get("STNAME"))
        rule = rules.get(street_key, {})
        category, note = _classify_parking_access(props, rules)
        props["PARKING_ACCESS"] = category
        props["PARKING_DISPLAY_STATUS"] = _somerville_parking_display_status(
            category
        )
        props["PARKING_NOTE"] = note
        props["PARKING_METER_COUNT_ESTIMATE"] = rule.get("meter_count_estimate")
        props["PARKING_METER_COUNT_CONFIDENCE"] = rule.get(
            "meter_count_confidence", "none"
        )
        props["PARKING_HAS_METERED_SEGMENT"] = bool(rule.get("has_metered_segment"))
        props["PARKING_HAS_TIME_LIMITED_SEGMENT"] = bool(
            rule.get("has_time_limited_segment")
        )
        props["SUNDAY_PERMIT_EXCEPTION"] = ownership == "public"
        if ownership == "public":
            props["PARKING_RULE_SOURCE"] = (
                "Somerville Traffic Commission Regulations"
            )
            props["PARKING_SOURCE_URL"] = SOMERVILLE_RULE_SOURCE_URL
        elif ownership == "private":
            props["PARKING_RULE_SOURCE"] = "Somerville GIS street ownership"
            props["PARKING_SOURCE_URL"] = SOMERVILLE_STREET_SOURCE_URL
        else:
            props["PARKING_RULE_SOURCE"] = ""
            props["PARKING_SOURCE_URL"] = ""
        props["PARKING_RULE_MATCH_LEVEL"] = (
            "street_name_partial_exceptions"
            if ownership == "public"
            and (
                rule.get("has_metered_segment")
                or rule.get("has_time_limited_segment")
            )
            else "citywide_baseline"
            if ownership == "public"
            else "street_ownership"
            if ownership == "private"
            else "none"
        )
        props["PARKING_CONFIDENCE"] = (
            "citywide_baseline_not_curb_specific"
            if ownership == "public"
            else "street_ownership"
            if ownership == "private"
            else "none"
        )
        props["PARKING_DATA_UPDATED_AT"] = _generated_at(PARKING_RULES_PATH)
        props["PARKING_SOURCE_DATE"] = _source_date_label(PARKING_RULES_PATH)
        corridor_row = next(
            (
                r
                for r in rule.get("schedule_d_rows", [])
                if isinstance(r, dict)
                and str(r.get("from") or "").strip().casefold().startswith("all unless otherwise")
            ),
            None,
        )
        if corridor_row and ownership == "public":
            props["CORRIDOR_RULE"] = corridor_row.get("restriction") or ""
            props["PARKING_NOTE"] = (
                f"Corridor Schedule D rule (unless otherwise posted): {corridor_row['restriction']}. "
                + props["PARKING_NOTE"]
            )
        updated_feature = dict(feature)
        updated_feature["properties"] = props
        features.append(updated_feature)

    medford_rules = load_medford_rules()
    medford_segment_rules = load_medford_segment_rules()
    medford_streets = load_medford_streets()
    for feature in medford_streets.get("features", []):
        props = dict(feature.get("properties", {}))
        segment_evidence = medford_segment_rules.get(
            str(props.get("MASSDOT_OBJECTID") or "")
        )
        if segment_evidence and segment_evidence.get("ownership"):
            props["OWNERSHIP"] = segment_evidence["ownership"]
            if segment_evidence.get("ownership_source"):
                props["OWNERSHIP_SOURCE"] = segment_evidence["ownership_source"]
        street_key = _normalize_street_name(props.get("STNAME"))
        rows = medford_rules.get(street_key, [])
        partial_rows = [
            row for row in rows if row.get("scope") == "partial_or_segment_specific"
        ]
        if segment_evidence:
            category = segment_evidence.get("parking_access") or "unknown"
            note = segment_evidence.get("parking_note") or ""
            match_level = segment_evidence.get("match_level") or "none"
        else:
            category, note = _classify_medford_parking_access(props, medford_rules)
            match_level = (
                ("street_name_partial_rows" if partial_rows else "street_name")
                if rows
                else "none"
            )
        schedule = medford_permit_schedule(rows) if category == "resident_permit_time_restricted" else None
        props["PARKING_ACCESS"] = category
        props["SUNDAY_PERMIT_EXCEPTION"] = props.get("OWNERSHIP") == "Public" and bool(medford_sunday_rule(rows))
        props["PERMIT_SCHEDULE"] = schedule
        props["PARKING_DISPLAY_STATUS"] = _parking_display_status(category)
        props["PARKING_NOTE"] = note
        if category == "private_rules_apply":
            if "Medford Engineering" in str(props.get("OWNERSHIP_SOURCE") or ""):
                props["PARKING_RULE_SOURCE"] = "Medford List of Public Roads and Private Ways"
                props["PARKING_SOURCE_URL"] = MEDFORD_OWNERSHIP_SOURCE_URL
            else:
                props["PARKING_RULE_SOURCE"] = "MassGIS/MassDOT Roads ownership"
                props["PARKING_SOURCE_URL"] = MEDFORD_STREET_SOURCE_URL
        else:
            props["PARKING_RULE_SOURCE"] = "Medford Resident Permit Parking Streets"
            props["PARKING_SOURCE_URL"] = MEDFORD_RULE_SOURCE_URL
        props["PARKING_RULE_MATCH_LEVEL"] = match_level
        props["PARKING_CONFIDENCE"] = (
            segment_evidence.get("confidence") if segment_evidence else None
        )
        props["PARKING_DATA_UPDATED_AT"] = _generated_at(MEDFORD_SEGMENT_RULES_PATH)
        props["PARKING_SOURCE_DATE"] = _source_date_label(MEDFORD_RULES_PATH)
        props["PARKING_MEDFORD_RULE_COUNT"] = len(rows)
        props["PARKING_MEDFORD_PARTIAL_RULE_COUNT"] = len(partial_rows)
        props["PARKING_MEDFORD_MATCHED_PARTIAL_RULE_COUNT"] = (
            segment_evidence.get("matched_partial_rule_count", 0)
            if segment_evidence
            else 0
        )
        props["PARKING_MEDFORD_RULE_SUMMARY"] = (segment_evidence or {}).get("rule_summary") or " | ".join(
            row.get("restriction_text") or row.get("permit_type") or "Permit type missing"
            for row in rows[:3]
        )
        updated_feature = dict(feature)
        updated_feature["properties"] = props
        features.append(updated_feature)

    cambridge_rules = load_cambridge_rules()
    cambridge_streets = load_cambridge_streets()
    for feature in cambridge_streets.get("features", []):
        props = dict(feature.get("properties", {}))
        rule = cambridge_rules.get(props.get("CAMBRIDGE_SEGMENT_ID"), {})
        category, note = _classify_cambridge_parking_access(props, cambridge_rules)
        meter_count = rule.get("meter_count_estimate", 0)
        active_meter_count = rule.get("active_meter_count_estimate", 0)
        accessible_count = rule.get("accessible_space_count", 0)
        if meter_count:
            match_level = rule.get("meter_match_confidence", "nearest_street_approx")
        elif accessible_count:
            match_level = "nearest_segment_approx"
        else:
            match_level = "none"
        props["PARKING_ACCESS"] = category
        props["PARKING_DISPLAY_STATUS"] = _parking_display_status(category)
        props["PARKING_NOTE"] = note
        props["PARKING_RULE_SOURCE"] = ""
        props["PARKING_SOURCE_URL"] = ""
        props["PARKING_RULE_MATCH_LEVEL"] = ""
        props["PARKING_CONFIDENCE"] = "none"
        props["PARKING_EVIDENCE"] = _cambridge_evidence_category(rule)
        props["PARKING_EVIDENCE_SOURCE"] = "Cambridge GIS parking evidence layers"
        props["PARKING_EVIDENCE_SOURCE_URL"] = CAMBRIDGE_PARKING_SOURCE_URL
        props["PARKING_EVIDENCE_MATCH_LEVEL"] = match_level
        props["PARKING_EVIDENCE_CONFIDENCE"] = (
            "low" if meter_count or accessible_count else "none"
        )
        props["PARKING_DATA_UPDATED_AT"] = _generated_at(CAMBRIDGE_RULES_PATH)
        props["PARKING_SOURCE_DATE"] = _source_date_label(CAMBRIDGE_RULES_PATH)
        props["PARKING_CAMBRIDGE_METER_COUNT_ESTIMATE"] = meter_count
        props["PARKING_CAMBRIDGE_ACTIVE_METER_COUNT_ESTIMATE"] = active_meter_count
        props["PARKING_CAMBRIDGE_INACTIVE_METER_COUNT_ESTIMATE"] = max(
            int(meter_count or 0) - int(active_meter_count or 0), 0
        )
        props["PARKING_CAMBRIDGE_ACCESSIBLE_SPACE_COUNT"] = accessible_count
        props["PARKING_CAMBRIDGE_METER_HOURS"] = _format_count_values(
            rule.get("meter_operation_hours", [])
        )
        props["PARKING_CAMBRIDGE_METER_MAX_TIMES"] = _format_count_values(
            rule.get("meter_max_times", [])
        )
        props["PARKING_CAMBRIDGE_METER_RATES"] = _format_count_values(
            rule.get("meter_rates", [])
        )
        props["PARKING_CAMBRIDGE_MATCH_DISTANCE"] = _format_distance_summary(
            rule.get("meter_match_distance_meters")
        )
        updated_feature = dict(feature)
        updated_feature["properties"] = props
        features.append(updated_feature)

    brookline_rules = load_brookline_rules()
    brookline_updated = _generated_at(BROOKLINE_RULES_PATH)
    brookline_source_date = _source_date_label(BROOKLINE_RULES_PATH)
    for feature in load_brookline_streets().get("features", []):
        props = dict(feature.get("properties", {}))
        seg_id = str(props.get("MASSDOT_OBJECTID") or "")
        rule = brookline_rules.get(seg_id, {})
        ownership = str(props.get("OWNERSHIP") or "").strip().lower()
        meter_count = int(rule.get("meter_count_estimate") or 0)
        active_meter_count = int(rule.get("active_meter_count_estimate") or 0)
        accessible_count = int(rule.get("accessible_space_count") or 0)
        if ownership == "private":
            category = "private_rules_apply"
            note = "Private way; parking rules are set by property owners and posted signage."
        elif active_meter_count > 0:
            category = "unknown"
            note = (
                f"Brookline GIS shows {active_meter_count} active public meter(s) near this block. "
                "Brookline also enforces a townwide 2-hour daytime limit (Mon–Sat) on non-metered "
                "streets and prohibits overnight street parking >1 hr from 2:00 AM–6:00 AM."
            )
        else:
            category = "unknown"
            note = (
                "Exact curb signs are not mapped here. Brookline enforces a townwide 2-hour daytime "
                "limit (Mon–Sat, exempt Sundays/holidays) and a 2:00 AM–6:00 AM overnight street parking ban."
            )
        props["PARKING_ACCESS"] = category
        props["PARKING_DISPLAY_STATUS"] = _parking_display_status(category)
        props["PARKING_NOTE"] = note
        props["PARKING_RULE_SOURCE"] = (
            "MassGIS/MassDOT Roads ownership" if category == "private_rules_apply" else ""
        )
        props["PARKING_SOURCE_URL"] = (
            BROOKLINE_PARKING_SOURCE_URL if category == "private_rules_apply" else ""
        )
        props["PARKING_RULE_MATCH_LEVEL"] = (
            "ownership_private" if category == "private_rules_apply" else ""
        )
        props["PARKING_CONFIDENCE"] = (
            "medium" if category == "private_rules_apply" else "none"
        )
        props["PARKING_EVIDENCE"] = _cambridge_evidence_category(rule)
        props["PARKING_EVIDENCE_SOURCE"] = "Town of Brookline GIS Public Parking"
        props["PARKING_EVIDENCE_SOURCE_URL"] = BROOKLINE_PARKING_SOURCE_URL
        props["PARKING_EVIDENCE_MATCH_LEVEL"] = (
            rule.get("meter_match_confidence", "nearest_segment_approx")
            if meter_count or accessible_count
            else "none"
        )
        props["PARKING_EVIDENCE_CONFIDENCE"] = "low" if meter_count or accessible_count else "none"
        props["PARKING_DATA_UPDATED_AT"] = brookline_updated
        props["PARKING_SOURCE_DATE"] = brookline_source_date
        props["PARKING_METER_BLOCK_COUNT"] = active_meter_count or None
        props["PARKING_METER_HOURS"] = _format_count_values(rule.get("meter_operation_hours", []))
        props["PARKING_METER_MAX_TIMES"] = _format_count_values(rule.get("meter_max_times", []))
        props["PARKING_METER_RATES"] = _format_count_values(rule.get("meter_rates", []))
        props["PARKING_MATCH_DISTANCE"] = _format_distance_summary(rule.get("meter_match_distance_meters"))
        updated_feature = dict(feature)
        updated_feature["properties"] = props
        features.append(updated_feature)

    boston_rules = load_boston_rules()
    boston_updated = _generated_at(BOSTON_RULES_PATH)
    boston_source_date = _source_date_label(BOSTON_RULES_PATH)
    for feature in load_boston_streets().get("features", []):
        props = dict(feature.get("properties", {}))
        seg_id = str(props.get("MASSDOT_OBJECTID") or "")
        rule = boston_rules.get(seg_id, {})
        ownership = str(props.get("OWNERSHIP") or "").strip().lower()
        meter_count = int(rule.get("meter_count_estimate") or 0)
        active_meter_count = int(rule.get("active_meter_count_estimate") or 0)
        if ownership == "private":
            category = "private_rules_apply"
            note = "Private way; parking rules are set by property owners and posted signage."
        elif active_meter_count > 0:
            category = "unknown"
            note = (
                f"Curb-level resident rules are not mapped for this block. Boston GIS shows "
                f"{active_meter_count} active meter(s) near this segment; use the exact meter markers "
                "and posted signs rather than treating the whole street as metered."
            )
        else:
            category = "unknown"
            note = (
                "Curb-level parking rules are not mapped for this Boston street. Resident-only, "
                "street sweeping, tow-away, or posted limits may apply; check posted signs."
            )
        props["PARKING_ACCESS"] = category
        props["PARKING_DISPLAY_STATUS"] = _parking_display_status(category)
        props["PARKING_NOTE"] = note
        props["PARKING_RULE_SOURCE"] = (
            "MassGIS/MassDOT Roads ownership" if category == "private_rules_apply" else ""
        )
        props["PARKING_SOURCE_URL"] = (
            BOSTON_PARKING_SOURCE_URL if category == "private_rules_apply" else ""
        )
        props["PARKING_RULE_MATCH_LEVEL"] = (
            "ownership_private" if category == "private_rules_apply" else ""
        )
        props["PARKING_CONFIDENCE"] = (
            "medium" if category == "private_rules_apply" else "none"
        )
        props["PARKING_EVIDENCE"] = _cambridge_evidence_category(rule)
        props["PARKING_EVIDENCE_SOURCE"] = "City of Boston GIS Parking Meters"
        props["PARKING_EVIDENCE_SOURCE_URL"] = BOSTON_PARKING_SOURCE_URL
        props["PARKING_EVIDENCE_MATCH_LEVEL"] = (
            rule.get("meter_match_confidence", "nearest_segment_approx") if meter_count else "none"
        )
        props["PARKING_EVIDENCE_CONFIDENCE"] = "low" if meter_count else "none"
        props["PARKING_DATA_UPDATED_AT"] = boston_updated
        props["PARKING_SOURCE_DATE"] = boston_source_date
        props["PARKING_METER_BLOCK_COUNT"] = active_meter_count or None
        props["PARKING_METER_HOURS"] = _format_count_values(rule.get("meter_operation_hours", []))
        props["PARKING_METER_MAX_TIMES"] = _format_count_values(rule.get("meter_max_times", []))
        props["PARKING_MATCH_DISTANCE"] = _format_distance_summary(rule.get("meter_match_distance_meters"))
        updated_feature = dict(feature)
        updated_feature["properties"] = props
        features.append(updated_feature)

    revere_updated = _generated_at(REVERE_STREETS_PATH)
    revere_source_date = _source_date_label(REVERE_STREETS_PATH)
    for feature in load_revere_streets().get("features", []):
        props = dict(feature.get("properties", {}))
        category = props.get("PARKING_ACCESS") or "unknown"
        props["PARKING_ACCESS"] = category
        props["PARKING_DISPLAY_STATUS"] = _parking_display_status(category)
        props["PARKING_RULE_SOURCE"] = "City of Revere Resident Parking GIS"
        props["PARKING_SOURCE_URL"] = REVERE_PARKING_SOURCE_URL
        props["PARKING_DATA_UPDATED_AT"] = revere_updated
        props["PARKING_SOURCE_DATE"] = revere_source_date
        updated_feature = dict(feature)
        updated_feature["properties"] = props
        features.append(updated_feature)

    _enriched_streets_cache = {
        "type": "FeatureCollection",
        "features": features,
    }
    return _enriched_streets_cache


@lru_cache(maxsize=1)
def street_segments() -> dict:
    segments = {}
    for feature in get_enriched_streets()["features"]:
        props = feature["properties"]
        city = props["MUNICIPALITY"].lower()
        source_id = (
            props.get("CAMBRIDGE_SEGMENT_ID")
            or props.get("REVERE_OBJECTID")
            or props.get("MASSDOT_OBJECTID")
        )
        if source_id is None:
            # Somerville publishes no segment ID. Keep links stable across row reordering.
            source_id = hashlib.sha256(
                _encode_json([props.get("STNAME"), feature["geometry"]])
            ).hexdigest()[:20]
        key = f"{city}:{source_id}"
        if key in segments:
            raise ValueError(f"Duplicate mapped segment: {key}")
        segments[key] = feature
    return segments


def _geometry_bbox(geometry: dict) -> tuple[float, float, float, float] | None:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates")
    if not coords:
        return None
    if gtype == "Point":
        x, y = coords[0], coords[1]
        return (x, y, x, y)
    if gtype == "LineString":
        pts = coords
    elif gtype == "MultiLineString":
        pts = [p for line in coords for p in line]
    elif gtype == "Polygon":
        pts = [p for ring in coords for p in ring]
    elif gtype == "MultiPolygon":
        pts = [p for poly in coords for ring in poly for p in ring]
    else:
        return None
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _parse_bbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) != 4:
        raise HTTPException(status_code=422, detail="bbox must be west,south,east,north")
    try:
        west, south, east, north = (float(p) for p in parts)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="bbox values must be numbers") from exc
    if west > east or south > north:
        raise HTTPException(status_code=422, detail="bbox min coordinates must not exceed max coordinates")
    return (west, south, east, north)


def _bboxes_intersect(
    a: tuple[float, float, float, float] | None,
    b: tuple[float, float, float, float],
) -> bool:
    if a is None:
        return False
    return not (a[2] < b[0] or a[0] > b[2] or a[3] < b[1] or a[1] > b[3])


@lru_cache(maxsize=1)
def _map_street_features_indexed() -> list[tuple[tuple[float, float, float, float] | None, dict]]:
    fields = (
        "MUNICIPALITY",
        "STNAME",
        "PARKING_ACCESS",
        "PARKING_DISPLAY_STATUS",
        "SUNDAY_PERMIT_EXCEPTION",
        "PERMIT_SCHEDULE",
    )
    return [
        (
            _geometry_bbox(feature["geometry"]),
            {
                "type": "Feature",
                "id": key,
                "geometry": feature["geometry"],
                "properties": {field: feature["properties"].get(field) for field in fields},
            },
        )
        for key, feature in street_segments().items()
    ]


@lru_cache(maxsize=1)
def _encoded_map_streets() -> bytes:
    features = [feature for _, feature in _map_street_features_indexed()]
    return _encode_json({"type": "FeatureCollection", "features": features})


@lru_cache(maxsize=1)
def street_search_groups() -> dict:
    groups = {}
    for key, feature in street_segments().items():
        props = feature["properties"]
        name = props.get("STNAME")
        if not name:
            continue
        city = props["MUNICIPALITY"]
        bbox_tuple = _geometry_bbox(feature["geometry"])
        if not bbox_tuple:
            continue
        west, south, east, north = bbox_tuple
        group = groups.setdefault(
            (city, name),
            {
                "municipality": city,
                "name": name,
                "segment_ids": [],
                "mixed": False,
                "common_access": props["PARKING_ACCESS"],
                "bounds": [west, south, east, north],
            },
        )
        if group["common_access"] != props["PARKING_ACCESS"]:
            group["mixed"] = True
            group["common_access"] = None
        group["segment_ids"].append(key)
        bbox = group["bounds"]
        group["bounds"] = [
            min(west, bbox[0]),
            min(south, bbox[1]),
            max(east, bbox[2]),
            max(north, bbox[3]),
        ]
    return groups


@lru_cache(maxsize=1)
def _encoded_enriched_streets() -> bytes:
    return _encode_json(get_enriched_streets())


def _in_service(feature: dict) -> bool:
    return str(feature["properties"].get("STATUS") or "").strip().casefold() == "in service"


@lru_cache(maxsize=2)
def _cambridge_meters_indexed(
    active_only: bool,
) -> tuple[dict, list[tuple[tuple[float, float, float, float] | None, dict]]]:
    collection = load_cambridge_meter_spaces()
    features = [
        feature
        for feature in collection["features"]
        if not active_only or _in_service(feature)
    ]
    indexed = [(_geometry_bbox(feature["geometry"]), feature) for feature in features]
    metadata = {**collection.get("properties", {}), "feature_count": len(features)}
    return metadata, indexed


@lru_cache(maxsize=2)
def _encoded_cambridge_meter_spaces(active_only: bool) -> bytes:
    metadata, indexed = _cambridge_meters_indexed(active_only)
    return _encode_json(
        {
            "type": "FeatureCollection",
            "properties": metadata,
            "features": [feature for _, feature in indexed],
        }
    )


@lru_cache(maxsize=1)
def _cambridge_accessible_indexed() -> tuple[dict, list[tuple[tuple[float, float, float, float] | None, dict]]]:
    collection = load_cambridge_accessible_spaces()
    indexed = [
        (_geometry_bbox(feature["geometry"]), feature)
        for feature in collection.get("features", [])
    ]
    return collection.get("properties", {}), indexed


@lru_cache(maxsize=2)
def _regional_meters_indexed(
    active_only: bool,
) -> tuple[dict, list[tuple[tuple[float, float, float, float] | None, dict]]]:
    features = []
    for collection in (
        load_cambridge_meter_spaces(),
        load_brookline_meters(),
        load_boston_meters(),
    ):
        for feature in collection.get("features", []):
            if not active_only or _in_service(feature):
                features.append(feature)
    indexed = [(_geometry_bbox(feature["geometry"]), feature) for feature in features]
    metadata = {"scope": "regional", "feature_count": len(features)}
    return metadata, indexed


@lru_cache(maxsize=1)
def _regional_accessible_indexed() -> tuple[dict, list[tuple[tuple[float, float, float, float] | None, dict]]]:
    features = [
        *load_cambridge_accessible_spaces().get("features", []),
        *load_brookline_accessible_spaces().get("features", []),
    ]
    indexed = [(_geometry_bbox(feature["geometry"]), feature) for feature in features]
    return {"scope": "regional", "feature_count": len(features)}, indexed


@lru_cache(maxsize=1)
def _encoded_public_parking_facilities() -> bytes:
    return _encode_json(load_public_parking_facilities())


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    """Render the main map page."""
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "request": request,
            "app_version": APP_VERSION,
            "static_version": STATIC_VERSION,
        },
    )


@app.get("/api/version")
def get_version():
    """Return running application version for deployment verification."""
    return _json_response({"app_version": APP_VERSION, "static_version": STATIC_VERSION})


@app.api_route("/api/health", methods=["GET", "HEAD"])
def get_health(request: Request):
    """Return a lightweight health response without loading map datasets."""
    if request.method == "HEAD":
        return Response(status_code=200, media_type="application/json")
    return _json_response({"status": "ok", "app_version": APP_VERSION})


@app.get("/api/streets")
def get_streets(
    view: Literal["full", "map"] = "full",
    bbox: str | None = Query(default=None, max_length=120),
):
    """Return GeoJSON with either complete details or just the map styling fields."""
    parsed_bbox = _parse_bbox(bbox)
    if view == "map":
        if parsed_bbox:
            filtered = [
                feature
                for fbbox, feature in _map_street_features_indexed()
                if _bboxes_intersect(fbbox, parsed_bbox)
            ]
            return _encoded_json_response(
                _encode_json({"type": "FeatureCollection", "features": filtered})
            )
        return _encoded_json_response(_encoded_map_streets())
    return _encoded_json_response(_encoded_enriched_streets())


@lru_cache(maxsize=1)
def _visitor_options() -> bytes:
    return _encode_json([
        *somerville_options(load_streets()["features"], load_parking_rules(),
                            _normalize_street_name, SOMERVILLE_RULE_SOURCE_URL),
        *cambridge_options(load_cambridge_meter_spaces()["features"], CAMBRIDGE_PARKING_SOURCE_URL),
        *brookline_options(load_brookline_meters()["features"], BROOKLINE_PARKING_SOURCE_URL),
        *boston_options(load_boston_meters()["features"], BOSTON_PARKING_SOURCE_URL),
        *facility_options(load_public_parking_facilities()["features"]),
        *medford_sunday_options(load_medford_streets()["features"], load_medford_rules(),
                                _normalize_street_name, MEDFORD_RULE_SOURCE_URL),
        *revere_options(load_revere_streets()["features"], REVERE_PARKING_SOURCE_URL),
    ])


@app.get("/api/destinations")
def find_destinations(q: str = Query(min_length=2, max_length=120)):
    return {"results": search_destinations(q, load_public_parking_facilities()["features"])}


@app.get("/api/visitor-parking")
def get_visitor_parking():
    return _encoded_json_response(_visitor_options())


@app.get("/api/parking-evidence/meters")
def get_regional_meters(
    active_only: bool = False,
    bbox: str | None = Query(default=None, max_length=120),
):
    """Return mapped meter evidence across Cambridge, Brookline, and Boston."""
    parsed_bbox = _parse_bbox(bbox)
    metadata, indexed = _regional_meters_indexed(active_only)
    if parsed_bbox:
        features = [
            feature
            for fbbox, feature in indexed
            if _bboxes_intersect(fbbox, parsed_bbox)
        ]
    else:
        features = [feature for _, feature in indexed]
    return _encoded_json_response(
        _encode_json(
            {
                "type": "FeatureCollection",
                "properties": {**metadata, "feature_count": len(features)},
                "features": features,
            }
        )
    )


@app.get("/api/parking-evidence/accessible")
def get_regional_accessible_spaces(
    bbox: str | None = Query(default=None, max_length=120),
):
    """Return mapped public accessible spaces across Cambridge and Brookline."""
    parsed_bbox = _parse_bbox(bbox)
    metadata, indexed = _regional_accessible_indexed()
    if parsed_bbox:
        features = [
            feature
            for fbbox, feature in indexed
            if _bboxes_intersect(fbbox, parsed_bbox)
        ]
    else:
        features = [feature for _, feature in indexed]
    return _json_response(
        {
            "type": "FeatureCollection",
            "properties": {**metadata, "feature_count": len(features)},
            "features": features,
        }
    )


@app.get("/api/parking-evidence/cambridge/meters")
def get_cambridge_meter_spaces(
    active_only: bool = False,
    bbox: str | None = Query(default=None, max_length=120),
):
    """Return Cambridge metered-space evidence geometry as GeoJSON."""
    parsed_bbox = _parse_bbox(bbox)
    if parsed_bbox:
        metadata, indexed = _cambridge_meters_indexed(active_only)
        features = [
            feature
            for fbbox, feature in indexed
            if _bboxes_intersect(fbbox, parsed_bbox)
        ]
        return _encoded_json_response(
            _encode_json(
                {
                    "type": "FeatureCollection",
                    "properties": {**metadata, "feature_count": len(features)},
                    "features": features,
                }
            )
        )
    return _encoded_json_response(_encoded_cambridge_meter_spaces(active_only))


@app.get("/api/parking-evidence/cambridge/accessible")
def get_cambridge_accessible_spaces(
    bbox: str | None = Query(default=None, max_length=120),
):
    """Return Cambridge accessible-space evidence geometry as GeoJSON."""
    parsed_bbox = _parse_bbox(bbox)
    if parsed_bbox:
        metadata, indexed = _cambridge_accessible_indexed()
        features = [
            feature
            for fbbox, feature in indexed
            if _bboxes_intersect(fbbox, parsed_bbox)
        ]
        return _json_response(
            {
                "type": "FeatureCollection",
                "properties": {**metadata, "feature_count": len(features)},
                "features": features,
            }
        )
    return _json_response(load_cambridge_accessible_spaces())


@app.get("/api/parking-evidence/public-facilities")
def get_public_parking_facilities():
    """Return source-backed public lot and garage locations as GeoJSON."""
    return _encoded_json_response(_encoded_public_parking_facilities())


@app.get("/api/parking-evidence/imagery")
def get_imagery_index():
    """Return street-level imagery metadata evidence as GeoJSON."""
    return _json_response(load_imagery_index())


@app.get("/api/parking-evidence/imagery/detections")
def get_imagery_detections():
    """Return image-derived parking evidence detections as GeoJSON."""
    return _json_response(load_imagery_detections())


@app.get("/api/parking-evidence/imagery/reference-signs")
def get_imagery_reference_signs():
    """Return Mapillary parking-sign reference features as GeoJSON."""
    return _json_response(load_imagery_reference_signs())


@app.get("/api/parking-evidence/imagery/reference-matches")
def get_imagery_reference_matches():
    """Return image detections matched to parking-sign reference features."""
    return _json_response(load_imagery_reference_matches())


@app.get("/api/streets/segments/{segment_id}")
def get_street_details(segment_id: str):
    feature = street_segments().get(segment_id)
    if feature is None:
        raise HTTPException(status_code=404, detail="Unknown street segment")
    props = dict(feature["properties"])
    if (
        props["MUNICIPALITY"] == "Somerville"
        and str(props.get("OWNERSHIP")).casefold() == "public"
    ):
        rule = load_parking_rules().get(_normalize_street_name(props.get("STNAME")), {})
        props["SCHEDULE_ROWS"] = [
            {"schedule": schedule, **row}
            for schedule in ("D", "F")
            for row in rule.get(f"schedule_{schedule.lower()}_rows", [])
            if isinstance(row, dict)
        ]
    if props["MUNICIPALITY"] == "Boston":
        sweeping = load_boston_street_sweeping().get(
            _normalize_street_name(props.get("STNAME")), []
        )
        if sweeping:
            props["SWEEPING_ROWS"] = sweeping
            props["SWEEPING_SOURCE_URL"] = BOSTON_SWEEPING_SOURCE_URL
    return _json_response(props)


@lru_cache(maxsize=1)
def _street_search_index() -> list[tuple[str, str, list[str], dict]]:
    """Pre-normalize street features once for fast, suffix-normalized search."""
    indexed = []
    for feature in get_enriched_streets().get("features", []):
        props = feature.get("properties") or {}
        city = str(props.get("MUNICIPALITY") or "").upper()
        norm_name = _normalize_street_name(props.get("STNAME"))
        indexed.append((city, norm_name, norm_name.split(), feature))
    return indexed


@app.get("/api/streets/search")
def search_streets(
    q: str = Query(min_length=2, max_length=100),
    view: Literal["full", "summary"] = "full",
):
    """Search streets by normalized street name, municipality, or both."""
    norm_query = _normalize_street_name(q)
    norm_query = re.sub(r"\bMASS AVE\b", "MASSACHUSETTS AVE", norm_query)
    if len(norm_query) < 2:
        return _json_response({"results": []} if view == "summary" else {"type": "FeatureCollection", "features": []})

    indexed = _street_search_index()
    cities = ("BOSTON", "BROOKLINE", "CAMBRIDGE", "MEDFORD", "REVERE", "SOMERVILLE")

    # 1. Exact municipality search (e.g. "Cambridge", "Somerville", "Medford")
    if norm_query in cities:
        filtered_features = [f for city, _, _, f in indexed if city == norm_query]
    else:
        # 2. Exact normalized street name match (e.g. "Cambridge St" stays exact, not city+street)
        exact_street = [f for _, norm_name, _, f in indexed if norm_name == norm_query]
        if exact_street:
            filtered_features = exact_street
        else:
            # 3. Disambiguate optional municipality term at start or end ("Otis Street Cambridge", "Cambridge Otis St")
            tokens = norm_query.split()
            city_filter = None
            street_tokens = tokens
            if len(tokens) >= 2 and tokens[-1] in cities:
                city_filter = tokens[-1]
                street_tokens = tokens[:-1]
            elif len(tokens) >= 2 and tokens[0] in cities:
                city_filter = tokens[0]
                street_tokens = tokens[1:]

            street_query = " ".join(street_tokens)
            # Prefer exact normalized street match within optional city, then whole-token match, then prefix match.
            exact_in_city = [
                f
                for city, norm_name, _, f in indexed
                if (not city_filter or city == city_filter) and norm_name == street_query
            ]
            if exact_in_city:
                filtered_features = exact_in_city
            else:
                word_matches = [
                    f
                    for city, _, name_tokens, f in indexed
                    if (not city_filter or city == city_filter)
                    and name_tokens
                    and all(tok in name_tokens for tok in street_tokens)
                ]
                if word_matches:
                    filtered_features = word_matches
                else:
                    filtered_features = [
                        f
                        for city, _, name_tokens, f in indexed
                        if (not city_filter or city == city_filter)
                        and name_tokens
                        and all(
                            any(nt.startswith(tok) for nt in name_tokens)
                            for tok in street_tokens
                        )
                    ]

    if view == "summary":
        groups = street_search_groups()
        keys = dict.fromkeys(
            (f["properties"]["MUNICIPALITY"], f["properties"].get("STNAME"))
            for f in filtered_features
        )
        return _json_response(
            {"results": [groups[key] for key in keys if key in groups]}
        )
    return _json_response({"type": "FeatureCollection", "features": filtered_features})


@app.get("/api/stats")
def get_stats():
    """Return statistics about the street data."""
    global _stats_cache
    if _stats_cache is not None:
        return _json_response(_stats_cache)

    streets = get_enriched_streets()
    features = streets.get("features", [])

    # Count unique street names
    street_names = set()
    municipality_counts = {}
    ownership_counts = {}
    func_class_counts = {}

    for f in features:
        props = f.get("properties", {})
        name = props.get("STNAME")
        municipality = props.get("MUNICIPALITY", "Unknown")
        if name:
            street_names.add((municipality, _normalize_street_name(str(name))))
        municipality_counts[municipality] = municipality_counts.get(municipality, 0) + 1

        ownership = str(props.get("OWNERSHIP") or "Unknown")
        ownership_counts[ownership] = ownership_counts.get(ownership, 0) + 1

        func_class = str(props.get("FUNC_CLASS") or "Unknown")
        func_class_counts[func_class] = func_class_counts.get(func_class, 0) + 1

    parking_access_counts = {}
    parking_display_counts = {}

    for f in features:
        props = f.get("properties", {})
        access = props.get("PARKING_ACCESS", "unknown")
        parking_access_counts[access] = parking_access_counts.get(access, 0) + 1
        display_status = props.get("PARKING_DISPLAY_STATUS", "unknown")
        parking_display_counts[display_status] = (
            parking_display_counts.get(display_status, 0) + 1
        )

    cambridge_meters = load_cambridge_meter_spaces().get("features", [])
    cambridge_accessible = load_cambridge_accessible_spaces().get("features", [])
    brookline_meters = load_brookline_meters().get("features", [])
    brookline_accessible = load_brookline_accessible_spaces().get("features", [])
    boston_meters = load_boston_meters().get("features", [])
    public_facilities = load_public_parking_facilities().get("features", [])
    cambridge_active_meters = sum(_in_service(feature) for feature in cambridge_meters)
    brookline_active_meters = sum(_in_service(feature) for feature in brookline_meters)
    boston_active_meters = sum(_in_service(feature) for feature in boston_meters)
    parking_evidence_counts = {
        "cambridge_meter_spaces": len(cambridge_meters),
        "cambridge_active_meter_spaces": cambridge_active_meters,
        "cambridge_accessible_spaces": len(cambridge_accessible),
        "brookline_meter_spaces": len(brookline_meters),
        "brookline_active_meter_spaces": brookline_active_meters,
        "brookline_accessible_spaces": len(brookline_accessible),
        "boston_meter_spaces": len(boston_meters),
        "boston_active_meter_spaces": boston_active_meters,
        "total_active_meter_spaces": (
            cambridge_active_meters + brookline_active_meters + boston_active_meters
        ),
        "total_accessible_spaces": len(cambridge_accessible) + len(brookline_accessible),
        "public_parking_facilities": len(public_facilities),
        "boston_public_parking_facilities": sum(
            1
            for feature in public_facilities
            if feature.get("properties", {}).get("MUNICIPALITY") == "Boston"
        ),
        "brookline_public_parking_facilities": sum(
            1
            for feature in public_facilities
            if feature.get("properties", {}).get("MUNICIPALITY") == "Brookline"
        ),
        "cambridge_public_parking_facilities": sum(
            1
            for feature in public_facilities
            if feature.get("properties", {}).get("MUNICIPALITY") == "Cambridge"
        ),
        "medford_public_parking_facilities": sum(
            1 for feature in public_facilities
            if feature.get("properties", {}).get("MUNICIPALITY") == "Medford"
        ),
        "somerville_public_parking_facilities": sum(
            1
            for feature in public_facilities
            if feature.get("properties", {}).get("MUNICIPALITY") == "Somerville"
        ),
    }

    _stats_cache = {
        "total_segments": len(features),
        "unique_streets": len(street_names),
        "municipalities": municipality_counts,
        "ownership": ownership_counts,
        "functional_class": func_class_counts,
        "parking_access": parking_access_counts,
        "parking_display": parking_display_counts,
        "parking_evidence": parking_evidence_counts,
    }
    return _json_response(_stats_cache)


def main():
    """Run the development server."""
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port, proxy_headers=True)


if __name__ == "__main__":
    main()
