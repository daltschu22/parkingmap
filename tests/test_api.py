from __future__ import annotations

from collections import Counter

from fastapi.testclient import TestClient

from app import APP_VERSION, app


client = TestClient(app)


def test_health_is_lightweight_and_hardened():
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "app_version": APP_VERSION}
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cross-origin-resource-policy"] == "same-origin"
    assert "geolocation=(self)" in response.headers["permissions-policy"]
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "base-uri 'none'" in response.headers["content-security-policy"]
    assert "form-action 'self'" in response.headers["content-security-policy"]
    assert "strict-transport-security" not in response.headers

    https_response = client.get("/api/health", headers={"X-Forwarded-Proto": "https"})
    assert https_response.headers["strict-transport-security"] == (
        "max-age=31536000; includeSubDomains"
    )

    head_response = client.head("/api/health")
    assert head_response.status_code == 200
    assert head_response.content == b""
    assert head_response.headers["x-content-type-options"] == "nosniff"


def test_stats_normalizes_missing_ownership():
    response = client.get("/api/stats")

    assert response.status_code == 200
    ownership = response.json()["ownership"]
    assert "null" not in ownership
    assert ownership["Unknown"] > 0


def test_stats_separate_cambridge_point_evidence_from_street_rules():
    response = client.get("/api/stats")

    assert response.status_code == 200
    stats = response.json()
    evidence = stats["parking_evidence"]
    assert evidence["cambridge_meter_spaces"] == 3310
    assert evidence["cambridge_active_meter_spaces"] == 2562
    assert evidence["cambridge_accessible_spaces"] == 154
    assert evidence["brookline_meter_spaces"] == 1734
    assert evidence["brookline_active_meter_spaces"] == 1705
    assert evidence["brookline_accessible_spaces"] == 207
    assert evidence["boston_meter_spaces"] == 6954
    assert evidence["boston_active_meter_spaces"] == 6954
    assert evidence["total_active_meter_spaces"] == 2562 + 1705 + 6954
    assert evidence["total_accessible_spaces"] == 154 + 207
    assert evidence["public_parking_facilities"] == 86
    assert evidence["boston_public_parking_facilities"] == 32
    assert evidence["brookline_public_parking_facilities"] == 16
    assert evidence["medford_public_parking_facilities"] == 7
    assert evidence["cambridge_public_parking_facilities"] == 11
    assert evidence["somerville_public_parking_facilities"] == 20
    assert stats["parking_access"]["unknown"] >= 2643
    assert stats["parking_access"].get("metered_segments_known", 0) == 0
    assert stats["parking_display"]["restricted"] > 774
    assert stats["parking_display"]["unknown"] > 20000


def test_large_street_response_is_compressed_and_has_provenance():
    response = client.get("/api/streets", headers={"Accept-Encoding": "gzip"})

    assert response.status_code == 200
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["cache-control"].startswith("public, max-age=300")
    first_feature = response.json()["features"][0]
    properties = first_feature["properties"]
    assert properties["PARKING_RULE_SOURCE"]
    assert properties["PARKING_SOURCE_URL"].startswith("https://")
    assert "PARKING_CONFIDENCE" in properties
    assert properties["PARKING_DISPLAY_STATUS"] in {
        "metered",
        "open_time_limited",
        "restricted",
        "unknown",
    }


def test_cambridge_search_keeps_street_rules_unknown_and_evidence_separate():
    response = client.get("/api/streets/search?q=Cambridge")

    assert response.status_code == 200
    properties = [feature["properties"] for feature in response.json()["features"]]
    cambridge = [row for row in properties if row.get("MUNICIPALITY") == "Cambridge"]
    assert len(cambridge) == 2643
    assert {row["PARKING_ACCESS"] for row in cambridge} == {"unknown"}
    assert {row["PARKING_DISPLAY_STATUS"] for row in cambridge} == {"unknown"}
    assert all(not row.get("PARKING_RULE_SOURCE") for row in cambridge)
    assert all(row.get("PARKING_EVIDENCE_SOURCE") for row in cambridge)
    assert any(row.get("PARKING_EVIDENCE") == "active_meter_spaces_nearby" for row in cambridge)


def test_somerville_citywide_permit_baseline_does_not_turn_every_street_red():
    response = client.get("/api/streets/search?q=Somerville")

    assert response.status_code == 200
    properties = [feature["properties"] for feature in response.json()["features"]]
    somerville = [row for row in properties if row.get("MUNICIPALITY") == "Somerville"]
    assert len(somerville) == 2299
    assert Counter(row["PARKING_DISPLAY_STATUS"] for row in somerville) == {
        "unknown": 2046,
        "restricted": 253,
    }
    assert all(
        row.get("OWNERSHIP") == "Private"
        for row in somerville
        if row["PARKING_DISPLAY_STATUS"] == "restricted"
    )


def test_search_can_disambiguate_a_street_with_municipality_terms():
    response = client.get("/api/streets/search", params={"q": "Cambridge Otis St"})

    assert response.status_code == 200
    properties = [feature["properties"] for feature in response.json()["features"]]
    assert properties
    assert {row["MUNICIPALITY"] for row in properties} == {"Cambridge"}
    assert {row["STNAME"] for row in properties} == {"Otis St"}


def test_exact_street_search_is_not_expanded_as_municipality_terms():
    response = client.get("/api/streets/search", params={"q": "Cambridge St"})

    assert response.status_code == 200
    properties = [feature["properties"] for feature in response.json()["features"]]
    assert properties
    assert "Cambridge" in {row["MUNICIPALITY"] for row in properties}
    assert all(
        str(row["STNAME"]).upper() in {"CAMBRIDGE ST", "CAMBRIDGE STREET"}
        for row in properties
    )


def test_search_rejects_unbounded_queries():
    response = client.get("/api/streets/search", params={"q": "x" * 101})

    assert response.status_code == 422


def test_public_facilities_are_exposed_and_experimental_imagery_is_not_in_ui():
    facilities = client.get("/api/parking-evidence/public-facilities")
    page = client.get("/")

    assert facilities.status_code == 200
    features = facilities.json()["features"]
    assert len(features) == 86
    assert {feature["properties"]["MUNICIPALITY"] for feature in features} == {
        "Boston",
        "Brookline",
        "Medford",
        "Cambridge",
        "Somerville",
    }
    assert "Public-access lots and garages" in page.text
    assert "Use my location" in page.text
    assert "/static/vendor/leaflet.markercluster@1.5.3" in page.text
    assert "https://unpkg.com" not in page.text
    assert "unpkg.com" not in page.headers["content-security-policy"]
    assert "Mapillary sign references" not in page.text
    assert "Reference-matched detections" not in page.text


def test_street_search_normalizes_suffixes_and_avoids_midword_substrings():
    for query, expected_cities in (
        ("Otis Street Cambridge", {"Cambridge"}),
        ("Beacon Street", {"Cambridge", "Somerville"}),
        ("Highland Avenue", {"Cambridge", "Medford", "Somerville"}),
        ("Main Street", {"Cambridge", "Medford", "Somerville"}),
        ("Massachusetts Avenue", {"Cambridge", "Medford"}),
        ("Mass Ave", {"Cambridge", "Medford"}),
    ):
        resp = client.get("/api/streets/search", params={"q": query, "view": "summary"})
        assert resp.status_code == 200
        cities = {row["municipality"] for row in resp.json()["results"]}
        assert expected_cities.issubset(cities), (query, cities)

    elm = client.get("/api/streets/search", params={"q": "Elm St Somerville", "view": "summary"})
    assert elm.status_code == 200
    names = {row["name"].upper() for row in elm.json()["results"]}
    assert "ELM ST" in names
    assert "BELMONT ST" not in names

    too_short = client.get("/api/streets/search", params={"q": ""})
    assert too_short.status_code == 422


def test_bbox_filtering_reduces_cambridge_meter_and_street_payloads():
    harvard = client.get(
        "/api/parking-evidence/cambridge/meters",
        params={"active_only": "true", "bbox": "-71.125,42.370,-71.115,42.378"},
    )
    medford = client.get(
        "/api/parking-evidence/cambridge/meters",
        params={"active_only": "true", "bbox": "-71.120,42.415,-71.100,42.425"},
    )
    bad = client.get(
        "/api/parking-evidence/cambridge/meters",
        params={"bbox": "not-a-bbox"},
    )
    assert harvard.status_code == 200
    assert 50 < len(harvard.json()["features"]) < 1000
    assert medford.status_code == 200
    assert len(medford.json()["features"]) == 0
    assert bad.status_code == 422

    map_slice = client.get(
        "/api/streets",
        params={"view": "map", "bbox": "-71.125,42.394,-71.118,42.399"},
    )
    assert map_slice.status_code == 200
    assert 10 < len(map_slice.json()["features"]) < 500


def test_street_details_include_real_source_date_and_schedules():
    # Somerville corridor rule + edition date
    som = client.get("/api/streets/search", params={"q": "Highland Ave Somerville", "view": "summary"}).json()["results"][0]
    detail = client.get(f"/api/streets/segments/{som['segment_ids'][0]}").json()
    assert "2026" in detail["PARKING_SOURCE_DATE"]
    assert detail.get("CORRIDOR_RULE")

    # Medford weekday time-window street exposes structured PERMIT_SCHEDULE
    charn = client.get("/api/streets/search", params={"q": "Charnwood Road Medford", "view": "summary"}).json()["results"][0]
    med_detail = client.get(f"/api/streets/segments/{charn['segment_ids'][0]}").json()
    assert med_detail["PERMIT_SCHEDULE"] == {
        "days": [1, 2, 3, 4, 5],
        "window": [420, 1140],
        "holidays_excluded": True,
    }


def test_regional_meters_accessible_sweeping_and_revere_segment_rules():
    # Boston Back Bay meters via unified regional endpoint (never showing $0.25 coin increment as rate)
    back_bay = client.get(
        "/api/parking-evidence/meters",
        params={"active_only": "true", "bbox": "-71.085,42.348,-71.070,42.354"},
    )
    assert back_bay.status_code == 200
    bb_features = back_bay.json()["features"]
    assert len(bb_features) > 100
    assert all(f["properties"]["MUNICIPALITY"] == "Boston" for f in bb_features)
    assert all(f["properties"].get("RATE") == "" for f in bb_features)

    # Brookline Coolidge Corner meters & accessible spaces
    coolidge = client.get(
        "/api/parking-evidence/meters",
        params={"active_only": "true", "bbox": "-71.128,42.340,-71.118,42.346"},
    )
    assert coolidge.status_code == 200
    bk_features = coolidge.json()["features"]
    assert len(bk_features) > 50
    assert any(f["properties"]["MUNICIPALITY"] == "Brookline" for f in bk_features)
    assert all(not f["properties"].get("PERMIT_ONLY") for f in bk_features)

    bk_acc = client.get(
        "/api/parking-evidence/accessible",
        params={"bbox": "-71.128,42.340,-71.118,42.346"},
    )
    assert bk_acc.status_code == 200
    assert any(f["properties"]["MUNICIPALITY"] == "Brookline" for f in bk_acc.json()["features"])

    # Boston street details include street sweeping rows
    newbury = client.get("/api/streets/search", params={"q": "Newbury Street Boston", "view": "summary"}).json()["results"][0]
    newbury_detail = client.get(f"/api/streets/segments/{newbury['segment_ids'][0]}").json()
    assert newbury_detail["MUNICIPALITY"] == "Boston"
    assert newbury_detail["PARKING_DISPLAY_STATUS"] == "unknown"
    assert newbury_detail.get("SWEEPING_ROWS")

    # Revere segment-level resident parking normalizes GIS '12PM-6AM' to midnight-6am
    revere_resp = client.get("/api/streets/search", params={"q": "Revere"})
    assert revere_resp.status_code == 200
    rev_props = [f["properties"] for f in revere_resp.json()["features"]]
    overnight = [p for p in rev_props if p.get("REVERE_RESTRICTION_RAW") == "12PM-6AM"]
    assert len(overnight) > 900
    assert overnight[0]["PERMIT_SCHEDULE"] == {
        "days": [0, 1, 2, 3, 4, 5, 6],
        "window": [0, 360],
        "holidays_excluded": True,
    }
    assert overnight[0]["PARKING_RULE_MATCH_LEVEL"] == "revere_gis_segment"
