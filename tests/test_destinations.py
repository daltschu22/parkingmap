from __future__ import annotations

import app as app_module
from destinations import destination_index, search_destinations


def _facilities():
    return app_module.load_public_parking_facilities()["features"]


def test_digit_leading_places_like_3_little_figs_are_searchable():
    results = search_destinations("3 Little Figs", _facilities())
    assert results
    assert results[0]["name"] == "3 Little Figs"
    assert results[0]["city"] == "Somerville"


def test_numeric_only_massgis_building_ids_are_filtered_out():
    _, places = destination_index()
    assert not any(
        kind == "Building" and name.strip().isdigit()
        for _, name, _, _, _, kind in places
    )


def test_major_local_squares_and_campuses_are_searchable():
    for query, expected_name, expected_city in (
        ("Inman Square", "Inman Square", "Cambridge"),
        ("Medford Square", "Medford Square", "Medford"),
        ("Assembly Row", "Assembly Row", "Somerville"),
        ("Bow Market", "Bow Market", "Somerville"),
        ("Tufts University", "Tufts University", "Medford"),
        ("MIT", "MIT", "Cambridge"),
        ("Teele Square", "Teele Square", "Somerville"),
        ("Haines Square", "Haines Square", "Medford"),
        ("Coolidge Corner", "Coolidge Corner", "Brookline"),
        ("Fenway Park", "Fenway Park", "Boston"),
        ("Boston City Hall", "Boston City Hall", "Boston"),
        ("Northeastern University", "Northeastern University", "Boston"),
        ("Revere City Hall", "Revere City Hall", "Revere"),
    ):
        results = search_destinations(query, _facilities())
        assert results, f"No results for {query}"
        assert any(
            r["name"] == expected_name and r["city"] == expected_city
            for r in results[:2]
        ), (query, results[:3])


def test_prefix_typeahead_works_for_addresses_and_places():
    addr = search_destinations("249 Pea", _facilities())
    assert any(r["name"] == "249 Pearl Street" for r in addr)

    place = search_destinations("Harv", _facilities())
    assert any("Harvard" in r["name"] for r in place)


def test_non_restaurant_somerville_licenses_have_accurate_kinds():
    amc = search_destinations("AMC Theatre Assembly Row", _facilities())
    assert amc and amc[0]["kind"] == "Theater"

    target = search_destinations("Target Store", _facilities())
    assert target and target[0]["kind"] == "Retail / market"
