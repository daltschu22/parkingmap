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
    assert "geolocation=(self)" in response.headers["permissions-policy"]
    assert "default-src 'self'" in response.headers["content-security-policy"]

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
    assert stats["parking_evidence"] == {
        "cambridge_meter_spaces": 3310,
        "cambridge_active_meter_spaces": 2562,
        "cambridge_accessible_spaces": 154,
        "public_parking_facilities": 38,
        "medford_public_parking_facilities": 7,
        "cambridge_public_parking_facilities": 11,
        "somerville_public_parking_facilities": 20,
    }
    assert stats["parking_access"]["unknown"] >= 2643
    assert stats["parking_access"].get("metered_segments_known", 0) == 0
    assert stats["parking_display"] == {
        "restricted": 774,
        "unknown": 6313,
    }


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
    assert {row["MUNICIPALITY"] for row in properties} == {"Cambridge"}
    assert {row["STNAME"] for row in properties} == {"Cambridge St"}


def test_search_rejects_unbounded_queries():
    response = client.get("/api/streets/search", params={"q": "x" * 101})

    assert response.status_code == 422


def test_public_facilities_are_exposed_and_experimental_imagery_is_not_in_ui():
    facilities = client.get("/api/parking-evidence/public-facilities")
    page = client.get("/")

    assert facilities.status_code == 200
    features = facilities.json()["features"]
    assert len(features) == 38
    assert {feature["properties"]["MUNICIPALITY"] for feature in features} == {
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
