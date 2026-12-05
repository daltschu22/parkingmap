from __future__ import annotations

import pytest

from build_parking_rules import meter_action
from curb_sections import match_section
from street_names import normalize_street_name
from visitor_parking import (
    boston_options,
    boston_pay_policy_schedule,
    boston_tow_away_closures,
    brookline_options,
    cambridge_options,
    closure_hours,
    daily_hours,
    facility_meter_schedule,
    medford_permit_schedule,
    meter_schedule,
    parse_max_minutes,
    revere_options,
)


def test_shared_street_normalization_handles_av_and_suffixes():
    assert normalize_street_name("Evergreen Av") == "EVERGREEN AVE"
    assert normalize_street_name("Otis Street") == "OTIS ST"
    assert normalize_street_name("Massachusetts Avenue") == "MASSACHUSETTS AVE"
    assert normalize_street_name("McGrath Hwy.") == "MCGRATH HWY"


@pytest.mark.parametrize(
    ("restriction", "expected"),
    [
        ("2 hour limit", "meter_listed"),
        ("8:00am-8:00pm, RPP 12:00am-8:00am", "meter_listed"),
        ("", "meter_listed"),
        ("415 ft", "meter_listed"),
        ("Install 4 parking meters", "installation"),
        ("Removal of 7 metered spaces", "removal"),
        ("Seasonal removal Apr 1 - Dec 1", "seasonal_removal"),
        ("2 NPAT 90 days", "other"),
        ("4 spaces restricted for use by actively charging electric vehicles", "other"),
    ],
)
def test_somerville_schedule_f_meter_action(restriction, expected):
    assert meter_action(restriction) == expected


def test_daily_hours_handles_omitted_meridian_and_hill_st_typo():
    liberty = daily_hours("2 hour except by permit 8am- 2:30am, permit only 2:30-8am")
    assert liberty["visitor_window"] == [480, 150]
    assert liberty["permit_window"] == [150, 480]

    hill = daily_hours(
        "2 hour parking except by permit 8:00am-2:30am, permit parking only 2:3am- 8:00am"
    )
    assert hill["visitor_window"] == [480, 150]
    assert hill["permit_window"] == [150, 480]

    holland = daily_hours("8:00am-8:00pm, RPP 12:00am-8:00am")
    assert holland["visitor_window"] == [480, 1200]
    assert holland["permit_window"] == [0, 480]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2 hour", 120),
        ("30 minute", 30),
        ("½ hour limit 8AM-6PM", 30),
        ("Metered parking, 3 hour limit, 8:00am-8:00pm", 180),
        ("15min parking", 15),
        ("0-3 hours free; 3-4 hours $3", None),
        ("No time limit listed", None),
    ],
)
def test_parse_max_minutes(text, expected):
    assert parse_max_minutes(text) == expected


def test_closure_hours_parses_multiple_clauses():
    parsed = closure_hours(
        "1st spot loading; No Parking-Farmers Market, Saturdays, May-October, 6:30am-2:00pm; "
        "No Parking-Street Cleaning, April 1st-December 31st, 1st & 3rd Mondays, 8:00am-12:00pm"
    )
    assert len(parsed["closures"]) == 2
    assert parsed["closures"][0] == {
        "day": 6,
        "months": [5, 10],
        "weeks": [],
        "window": [390, 840],
    }
    assert parsed["closures"][1] == {
        "day": 1,
        "months": [4, 12],
        "weeks": [1, 3],
        "window": [480, 720],
    }


def test_facility_meter_schedule_handles_lots_and_excludes_24_7_garages():
    cam_lot = (
        "Payment required Monday-Saturday except holidays. "
        "8 a.m.-6 p.m.: 2-hour maximum, $1.25/hour; 6-10 p.m.: 4-hour maximum, $2.00/hour."
    )
    sched, free_sun, free_hol = facility_meter_schedule("Cambridge", cam_lot)
    assert sched == [{"days": [1, 2, 3, 4, 5, 6], "window": [480, 1320]}]
    assert free_sun is True
    assert free_hol is True

    garage_sched, g_sun, g_hol = facility_meter_schedule(
        "Cambridge", "Open 24/7. Hourly, night, and weekend rates vary."
    )
    assert garage_sched is None
    assert g_sun is False
    assert g_hol is False

    som_sched, s_sun, s_hol = facility_meter_schedule(
        "Somerville", "Metered parking, 3 hour limit, 8:00am-8:00pm"
    )
    assert som_sched == [{"days": [1, 2, 3, 4, 5, 6], "window": [480, 1200]}]
    assert s_sun is True
    assert s_hol is True


def test_medford_permit_schedule_parses_weekday_and_overnight_windows():
    weekday = medford_permit_schedule(
        [{"scope": "street_level_time_window", "restriction_text": "7am - 12pm Monday - Friday, Holidays excluded"}]
    )
    assert weekday == {"days": [1, 2, 3, 4, 5], "window": [420, 720], "holidays_excluded": True}

    overnight = medford_permit_schedule(
        [{"scope": "street_level_time_window", "restriction_text": "10pm-6am, excluding Sundays & Holidays"}]
    )
    assert overnight == {"days": [1, 2, 3, 4, 5, 6], "window": [1320, 360], "holidays_excluded": True}

    always_on = medford_permit_schedule(
        [{"scope": "street_level_time_window", "restriction_text": "24/7"}]
    )
    assert always_on is None

    revere = medford_permit_schedule(
        [{"scope": "street_level_time_window", "restriction_text": "Monday - Saturday"}]
    )
    assert revere == {"days": [1, 2, 3, 4, 5, 6], "window": None, "holidays_excluded": False}


def test_cambridge_options_aggregates_spaces_per_block_with_count():
    features = [
        {
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[-71.100, 42.370], [-71.099, 42.370], [-71.099, 42.371], [-71.100, 42.370]]],
            },
            "properties": {
                "SPACE_ID": "CAMB-1",
                "STATUS": "In Service",
                "MATCHED_SEGMENT_ID": 42,
                "MATCHED_STREET": "Cambridge St",
                "RATE": "1.25",
                "MAX_TIME": "2 hour",
                "OPERATION_HOURS": "8:00AM-6:00PM",
            },
        },
        {
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[-71.102, 42.370], [-71.101, 42.370], [-71.101, 42.371], [-71.102, 42.370]]],
            },
            "properties": {
                "SPACE_ID": "CAMB-2",
                "STATUS": "In Service",
                "MATCHED_SEGMENT_ID": 42,
                "MATCHED_STREET": "Cambridge St",
                "RATE": "1.25",
                "MAX_TIME": "2 hour",
                "OPERATION_HOURS": "8:00AM-6:00PM",
            },
        },
        {
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[-71.103, 42.370], [-71.102, 42.370], [-71.102, 42.371], [-71.103, 42.370]]],
            },
            "properties": {
                "SPACE_ID": "CAMB-3",
                "STATUS": "Out of Service",
                "MATCHED_SEGMENT_ID": 42,
                "MATCHED_STREET": "Cambridge St",
                "RATE": "1.25",
                "MAX_TIME": "2 hour",
                "OPERATION_HOURS": "8:00AM-6:00PM",
            },
        },
    ]
    options = list(cambridge_options(features, "https://example.org"))
    assert len(options) == 1
    assert options[0]["space_count"] == 2
    assert "2 meter spaces" in options[0]["where"]
    assert options[0]["max_minutes"] == 120
    assert options[0]["free_sunday"] is True
    assert options[0]["free_holidays"] is True


def test_meter_schedule_rejects_empty_and_parses_multi_clause():
    assert meter_schedule("") is None
    assert meter_schedule("8:00AM-6:00PM (Mon-Fri); 8:00AM-10:00AM (Sat)") == [
        {"days": [1, 2, 3, 4, 5], "window": [480, 1080]},
        {"days": [6], "window": [480, 600]},
    ]


def test_curb_section_offsets_slice_single_block_and_reject_ambiguous():
    # Simple east-west segment ~100m long
    line = [(-71.120000, 42.396000), (-71.118780, 42.396000)]
    row = {
        "side": "North",
        "from": "20 ft east of Cedar St",
        "to": "100 ft east of Cedar St",
    }
    traces = match_section(row, "CEDAR ST", [line], {"CEDAR ST": {(-71.120000, 42.396000)}}, normalize_street_name)
    assert len(traces) == 1
    assert len(traces[0]) == 2
    # North side offset must have higher latitude than the centerline.
    assert all(lat > 42.396000 for lat, _lon in traces[0])


def test_boston_pay_policy_and_tow_away_parsing():
    sched, max_m, free_sun = boston_pay_policy_schedule(
        "08:00AM-08:00PM SAT $0.25 120, 09:30AM-04:00PM MON-FRI $0.25 120, 06:00PM-08:00PM MON-FRI $0.25 120"
    )
    assert max_m == 120
    assert free_sun is True
    assert len(sched) == 3
    assert sched[1] == {"days": [1, 2, 3, 4, 5], "window": [570, 960]}

    _, _, sun_free = boston_pay_policy_schedule("08:00AM-08:00PM SUN-SAT $0.25 120")
    assert sun_free is False

    closures = boston_tow_away_closures("04:00PM-06:00PM MON-FRI")
    assert len(closures) == 5
    assert closures[0]["window"] == [960, 1080]


def test_brookline_options_exclude_permit_only_and_attach_overnight_ban():
    features = [
        {
            "geometry": {"type": "Point", "coordinates": [-71.122, 42.342]},
            "properties": {
                "SPACE_ID": "B1",
                "STATUS": "In Service",
                "PERMIT_ONLY": False,
                "MATCHED_SEGMENT_ID": "100",
                "MATCHED_STREET": "Harvard St",
                "OPERATION_HOURS": "8:00AM-8:00PM (Mon-Sat)",
                "MAX_TIME": "3 hour",
                "RATE": "2.00",
                "RATE_DESC": "3 hr limit, 8AM - 8PM, $2.00/hr",
            },
        },
        {
            "geometry": {"type": "Point", "coordinates": [-71.123, 42.342]},
            "properties": {
                "SPACE_ID": "B2",
                "STATUS": "Permit Only",
                "PERMIT_ONLY": True,
                "MATCHED_SEGMENT_ID": "100",
                "MATCHED_STREET": "Harvard St",
                "OPERATION_HOURS": "7:00AM-8:00PM (Mon-Sat)",
                "MAX_TIME": "13 hour",
                "RATE": "2.00",
                "RATE_DESC": "13 hr limit, 7AM - 8PM, $2.00/hr PERMIT ONLY",
            },
        },
    ]
    opts = list(brookline_options(features, "https://www.brooklinema.gov/170/Parking"))
    assert len(opts) == 1
    assert opts[0]["rate"] == "2.00"
    assert opts[0]["max_minutes"] == 180
    assert opts[0]["permit_window"] == [120, 360]
    assert opts[0]["free_sunday"] is True
    assert opts[0]["free_holidays"] is True
