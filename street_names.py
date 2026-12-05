"""Shared street-name normalization for GIS layers, regulations, and search."""

from __future__ import annotations

import re

STREET_TOKEN_MAP = {
    "STREET": "ST",
    "ST": "ST",
    "AVENUE": "AVE",
    "AVE": "AVE",
    "AV": "AVE",
    "ROAD": "RD",
    "RD": "RD",
    "DRIVE": "DR",
    "DR": "DR",
    "PLACE": "PL",
    "PL": "PL",
    "COURT": "CT",
    "CT": "CT",
    "TERRACE": "TER",
    "TER": "TER",
    "PARKWAY": "PKWY",
    "PKWY": "PKWY",
    "SQUARE": "SQ",
    "SQ": "SQ",
    "HIGHWAY": "HWY",
    "HWY": "HWY",
    "LANE": "LN",
    "LN": "LN",
    "BOULEVARD": "BLVD",
    "BLVD": "BLVD",
    "CIRCLE": "CIR",
    "CIR": "CIR",
}


def normalize_street_name(value: object) -> str:
    """Normalize street names consistently across GIS, PDF schedules, and search."""
    if not value:
        return ""
    text = re.sub(r"[^A-Za-z0-9 ]+", " ", str(value).upper())
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    return " ".join(STREET_TOKEN_MAP.get(token, token) for token in text.split())
