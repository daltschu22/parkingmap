"""Compact visitor parking choices backed by a space, facility, or signed rule."""

from __future__ import annotations

import calendar
import re
from collections import defaultdict

from curb_sections import match_section
from destinations import exact_address


# Only convert explicitly published time spans to daily restrictions.
CLOCK = r"(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])\.?m?\.?"
CLOCK_OPT_MERIDIAN = r"(1[0-2]|0?[1-9])(?::([0-5]\d))?(?:\s*([ap])\.?m?\.?)?"
SPAN = re.compile(rf"(?<![\d:]){CLOCK}\s*(?:-|–|to)\s*{CLOCK}\b", re.I)
SPAN_FLEX = re.compile(rf"(?<![\d:]){CLOCK_OPT_MERIDIAN}\s*(?:-|–|to)\s*{CLOCK}\b", re.I)
PERMIT_ONLY = re.compile(
    r"\b(?:rpp(?: only)?|(?:resident\s+)?permit(?:\s+parking)?(?:\s+only)?)(?: from)?\s*$",
    re.I,
)


def _to_minutes(hour: str, minute: str | None, half: str) -> int:
    return (int(hour) % 12 + (12 if half.lower() == "p" else 0)) * 60 + int(minute or 0)


def time_window(match: re.Match) -> list[int]:
    h1, m1, half1, h2, m2, half2 = match.group(1, 2, 3, 4, 5, 6)
    if not half1:
        # Infer omitted starting meridian (e.g., "2:30-8am" -> 2:30am-8am, "6-10 p.m." -> 6pm-10pm).
        start_same = _to_minutes(h1, m1, half2)
        end = _to_minutes(h2, m2, half2)
        if start_same < end:
            half1 = half2
        else:
            half1 = "a" if half2.lower() == "p" else "p"
    return [_to_minutes(h1, m1, half1), _to_minutes(h2, m2, half2)]


def _fix_known_time_typos(text: str) -> str:
    # Somerville Schedule D (Hill St) prints "2:3am- 8:00am" for "2:30am-8:00am".
    return re.sub(r"\b2:3(?=\s*[ap]\.?m)", "2:30", text, flags=re.I)


def daily_hours(rule: str) -> dict:
    cleaned = _fix_known_time_typos(rule or "")
    cleaned = re.sub(r"\b(?:12\s*)?noon\b", "12pm", cleaned, flags=re.I)
    result = {}
    for match in SPAN_FLEX.finditer(cleaned):
        prefix = cleaned[: match.start()]
        if PERMIT_ONLY.search(prefix) and not re.search(r"\bexcept\s+(?:by\s+)?permit\s*$", prefix, re.I):
            result["permit_window"] = time_window(match)
        elif "visitor_window" not in result:
            result["visitor_window"] = time_window(match)
    days = re.search(r"\bmon(?:day)?\s*[-–]\s*(fri(?:day)?|sat(?:urday)?)\b", cleaned, re.I)
    if days and "visitor_window" in result:
        result["visitor_days"] = [1, 2, 3, 4, 5]
        if days[1].lower().startswith("sat"):
            result["visitor_days"].append(6)
        return result
    # Preserve other day-qualified schedules in the original text.
    if re.search(r"\b(?:mon|tue|wed|thu|fri|sat|sun)", cleaned, re.I):
        return {}
    return result


def parse_max_minutes(text: str | None) -> int | None:
    """Extract a published maximum stay duration in minutes, if present."""
    if not text:
        return None
    cleaned = text.casefold()
    if re.search(r"\b(?:½|1/2)\s*[- ]?\s*(?:hour|hr)\b", cleaned):
        return 30
    match = re.search(
        r"\b(\d+)\s*[- ]?\s*(hours?|hrs?|h|minutes?|mins?)\b"
        r"(?:\s*(?:max(?:imum)?|limit|parking|meter|except))?",
        cleaned,
    )
    if not match:
        return None
    # Skip durations like "0-3 hours free" (not a hard stay cap) or "for 90 days".
    prefix = cleaned[: match.start()]
    if re.search(r"\b0\s*[-–]\s*$", prefix):
        return None
    value = int(match.group(1))
    unit = match.group(2)
    minutes = value * 60 if unit.startswith("h") else value
    return minutes if 5 <= minutes <= 840 else None


def meter_schedule(hours: str | None) -> list[dict] | None:
    """Only return a payment schedule when every published clause is understood."""
    if not (hours or "").strip():
        return None
    schedule = []
    for clause in (hours or "").replace("–", "-").split(";"):
        clause = clause.strip()
        if not clause:
            continue
        span = SPAN.match(clause)
        if not span:
            return None
        days = re.sub(r"[ ()-]", "", clause[span.end() :]).lower()
        masks = {
            "": [1, 2, 3, 4, 5, 6],
            "monfri": [1, 2, 3, 4, 5],
            "monsat": [1, 2, 3, 4, 5, 6],
            "sat": [6],
        }
        if days not in masks:
            return None
        schedule.append({"days": masks[days], "window": time_window(span)})
    return schedule or None


def facility_meter_schedule(municipality: str, regulations: str) -> tuple[list[dict] | None, bool, bool]:
    """Return (meter_schedule, free_sunday, free_holidays) for municipal paid lots."""
    text = regulations or ""
    low = text.casefold()
    if "open 24/7" in low or "0-3 hours free" in low or "customer" in low:
        return None, False, False

    if municipality == "Cambridge" and "monday-saturday" in low:
        spans = [time_window(m) for m in SPAN_FLEX.finditer(text)]
        if spans:
            start = min(w[0] for w in spans)
            end = max(w[1] for w in spans)
            return [{"days": [1, 2, 3, 4, 5, 6], "window": [start, end]}], True, True

    if municipality == "Somerville" and low.startswith("metered parking"):
        spans = [time_window(m) for m in SPAN_FLEX.finditer(text)]
        if spans:
            return [{"days": [1, 2, 3, 4, 5, 6], "window": spans[0]}], True, True

    if municipality == "Medford" and "monday-saturday" in low:
        spans = [time_window(m) for m in SPAN_FLEX.finditer(text)]
        if spans:
            return [{"days": [1, 2, 3, 4, 5, 6], "window": spans[0]}], True, True

    if municipality == "Brookline" and "metered" in low:
        spans = [time_window(m) for m in SPAN_FLEX.finditer(text)]
        if spans:
            return [{"days": [1, 2, 3, 4, 5, 6], "window": spans[0]}], True, True

    if municipality == "Boston" and "free on sundays" in low:
        return None, True, True

    return None, False, False


def closure_hours(restrictions: str | None) -> dict:
    """Parse all weekday/seasonal closure clauses from municipal lot restrictions."""
    if not restrictions:
        return {}
    weekdays = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
    closures = []
    for raw_clause in restrictions.split(";"):
        clause = raw_clause.strip()
        if "No Parking-" not in clause:
            continue
        day = next((i for i, name in enumerate(weekdays) if name + "s" in clause), None)
        span = SPAN.search(clause)
        if day is None or not span:
            continue
        months = [i for i, name in enumerate(calendar.month_name) if name and name in clause]
        if months and len(months) != 2:
            continue
        closures.append(
            {
                "day": day,
                "months": months,
                "weeks": [1, 3] if "1st & 3rd" in clause else [],
                "window": time_window(span),
            }
        )
    if not closures:
        return {}
    return {"closure": closures[0], "closures": closures}


SUNDAY_EXCEPTION = re.compile(
    r"\b(?:except(?:ing)?|exclud(?:ing|es))\s+sundays?\b|"
    r"\bsundays?(?:\s*(?:&|and)\s*holidays?)?\s+excluded\b|"
    r"\b(?:monday|mon)\s*[-–]\s*(?:friday|fri|saturday|sat)\b",
    re.I,
)


def medford_permit_schedule(rows: list[dict] | None) -> dict | None:
    """Parse unambiguous street-level Medford permit enforcement windows.

    Returns {days, window, holidays_excluded} when all rows for a street specify
    the same clean street-level schedule (never for 24/7 or partial rows).
    """
    if not rows or not all(r.get("scope") == "street_level_time_window" for r in rows):
        return None
    text = (rows[0].get("restriction_text") or "").strip()
    if not text or "24/7" in text:
        return None
    if len({(r.get("restriction_text") or "").strip() for r in rows}) > 1:
        return None

    low = text.casefold()
    holidays_excluded = "holiday" in low
    span = SPAN_FLEX.search(text)
    window = time_window(span) if span else None

    if re.search(r"\bmon(?:day)?\s*[-–]\s*fri(?:day)?\b", low):
        days = [1, 2, 3, 4, 5]
    elif re.search(r"\bmon(?:day)?\s*[-–]\s*sat(?:urday)?\b", low) or SUNDAY_EXCEPTION.search(text):
        days = [1, 2, 3, 4, 5, 6]
    elif window is not None:
        days = [0, 1, 2, 3, 4, 5, 6]
    else:
        return None

    return {
        "days": days,
        "window": window,
        "holidays_excluded": holidays_excluded,
    }


def medford_sunday_rule(rows: list[dict] | None):
    """Only a street-wide, explicit exception can be applied to every block."""
    schedule = medford_permit_schedule(rows)
    if schedule and 0 not in schedule["days"]:
        return rows[0]
    return None


def medford_sunday_options(streets, rules, normalize, source):
    """Yield Medford street-wide off-hours/Sunday permit-exception options."""
    for street, rows in rules.items():
        for row in rows:
            match = re.fullmatch(
                r"24/7\. Sundays excluded in front of ([0-9, and]+) (.+) only\.",
                row.get("restriction_text", ""),
                re.I,
            )
            if not match or normalize(match[2]) != street:
                continue
            for number in re.findall(r"\d+", match[1]):
                address = f"{number} {row['street_name']}"
                point = exact_address(address, "Medford")
                if point:
                    yield dict(
                        kind="sunday",
                        name=row["street_name"],
                        city="Medford",
                        point=point,
                        anchor=address,
                        anchor_type="address",
                        where=f"In front of {address}",
                        rule=row["restriction_text"],
                        permit_schedule={"days": [1, 2, 3, 4, 5, 6], "window": None, "holidays_excluded": False},
                        source=f"{source}#page={row['page']}",
                        citation=f"Medford permit list · p. {row['page']}",
                    )
    seen = set()
    for feature in streets:
        props = feature["properties"]
        name = props.get("STNAME") or ""
        key = normalize(name)
        if key in seen or props.get("OWNERSHIP") != "Public":
            continue
        rows = rules.get(key)
        schedule = medford_permit_schedule(rows)
        if not schedule:
            continue
        # Only emit a visitor option if there is a real non-enforced period (e.g., Sunday or off-hours).
        if schedule["days"] == [0, 1, 2, 3, 4, 5, 6] and schedule["window"] is None:
            continue
        row = rows[0]
        geom = feature["geometry"]
        line = geom["coordinates"][0] if geom["type"] == "MultiLineString" else geom["coordinates"]
        a, b = line[(len(line) - 1) // 2], line[len(line) // 2]
        point = [round((a[i] + b[i]) / 2, 6) for i in (1, 0)]
        seen.add(key)
        yield dict(
            kind="sunday",
            name=name.title(),
            city="Medford",
            point=point,
            anchor=name.title(),
            anchor_type="street",
            where="Street reference · check the signed curb",
            rule=row["restriction_text"],
            permit_schedule=schedule,
            free_holidays=schedule["holidays_excluded"],
            source=f"{source}#page={row['page']}",
            citation=f"Medford permit list · p. {row['page']}",
        )


def public_time_limit(restriction: str) -> bool:
    text = restriction.casefold()
    if re.search(
        r"no parking|no stopping|tow zone|rescind|remov|proposed|seasonal|pick.?up|drop.?off|loading|charging|police|school|handicap|accessible",
        text,
    ):
        return False
    return bool(
        re.search(r"(?:\d+|½)\s*[- ]?\s*(?:hours?|hrs?|h|minutes?|mins?)\b", text)
    )


def somerville_options(streets, rules, normalize, source):
    # Only use a reference intersection shared by the named streets in the GIS.
    # An offset in a regulation is not itself an exact mapped curb or routing point.
    nodes = defaultdict(set)
    outgoing = defaultdict(list)
    ownership = defaultdict(set)
    for feature in streets:
        name = normalize(feature["properties"].get("STNAME"))
        ownership[name].add(feature["properties"].get("OWNERSHIP"))
        geom = feature["geometry"]
        lines = (
            geom["coordinates"]
            if geom["type"] == "MultiLineString"
            else [geom["coordinates"]]
        )
        for line in lines:
            for x, y, *_ in (line[0], line[-1]):
                nodes[name].add((round(x, 6), round(y, 6)))
            for oriented in (line, list(reversed(line))):
                node = tuple(round(v, 6) for v in oriented[0][:2])
                outgoing[name, node].append(oriented)

    locations = defaultdict(set)
    for street, endpoints in nodes.items():
        for endpoint in endpoints:
            locations[endpoint].add(street)
    for street, record in rules.items():
        crossings = defaultdict(set)
        for endpoint in nodes.get(street, {}):
            for other in locations[endpoint] - {street}:
                crossings[other].add(endpoint)
        for schedule, kind in (("f", "meter"), ("d", "limited")):
            for row in record.get(f"schedule_{schedule}_rows", []):
                restriction = row["restriction"]
                if kind == "meter" and row.get("action") not in {
                    "installation",
                    "meter_listed",
                }:
                    continue
                if kind == "limited" and not public_time_limit(restriction):
                    continue
                if re.search(
                    r"loading|charg(?:ing|er)|commercial|sporting event|school|disabled|handicap|taxi|bus stop|pick.?up|drop.?off",
                    restriction,
                    re.I,
                ):
                    continue
                if re.search(
                    r"(?:permit parking|rpp) only\s*$|temporary|for \d+ days",
                    restriction,
                    re.I,
                ):
                    continue
                anchor = None
                for text in (row["from"], row["to"]):
                    words = normalize(text).split()
                    # Strip only positional prefixes so a longer cross street cannot
                    # be mistaken for a shorter one with the same suffix.
                    candidate = re.sub(
                        r"^(?:AT |OPPOSITE |(?:APPROX(?:IMATELY)? )?\d+ (?:FT|FEET) (?:NORTH|SOUTH|EAST|WEST) OF )",
                        "",
                        " ".join(words),
                    )
                    if len(crossings.get(candidate, ())) == 1:
                        anchor = candidate
                        break
                limits = " → ".join(t for t in (row["from"], row["to"]) if t)
                anchor_type = "intersection"
                traces = []
                if anchor:
                    x, y = next(iter(crossings[anchor]))
                    if row["side"]:
                        where = f"{row['side']} side · {limits}"
                        traces = match_section(
                            row, anchor, outgoing[street, (x, y)], crossings, normalize
                        )
                    else:
                        where = f"Check signs for side · {limits}" if limits else f"Near {anchor.title()}"
                elif (
                    number := re.fullmatch(r"#?(\d+[A-Za-z]?)", row["from"].strip())
                ) and not row["to"]:
                    if row.get("action") == "installation":
                        continue
                    anchor = f"{number[1]} {street.title()}"
                    point = exact_address(anchor, "Somerville")
                    if point is None:
                        continue
                    y, x = point
                    anchor_type = "address"
                    where = (
                        f"{row['side']} side · near {anchor}"
                        if row["side"]
                        else f"Near {anchor}"
                    )
                else:
                    continue
                hours = daily_hours(restriction)
                display_rule = restriction or "Metered parking (citywide hours: Mon–Sat 8am–8pm)"
                extra: dict = {**hours}
                max_min = parse_max_minutes(restriction)
                if max_min is not None:
                    extra["max_minutes"] = max_min
                if kind == "meter":
                    # Somerville Parking Department: meters active Mon–Sat 8am–8pm, free Sundays & holidays.
                    meter_win = hours.get("visitor_window") or [480, 1200]
                    meter_days = hours.get("visitor_days") or [1, 2, 3, 4, 5, 6]
                    extra["meter_schedule"] = [{"days": meter_days, "window": meter_win}]
                    extra["free_sunday"] = True
                    extra["free_holidays"] = True
                if traces:
                    extra["section_traces"] = traces
                yield dict(
                    kind=kind,
                    name=street.title(),
                    city="Somerville",
                    point=[y, x],
                    where=where,
                    rule=display_rule,
                    anchor=anchor.title(),
                    anchor_type=anchor_type,
                    sunday_permit_exception=ownership[street] == {"Public"},
                    **extra,
                    source=f"{source}#page={row['page']}",
                    citation=f"Schedule {schedule.upper()} · p. {row['page']}",
                )


def _polygon_centroid(geom: dict) -> tuple[float, float]:
    ring = (
        geom["coordinates"][0]
        if geom["type"] == "MultiPolygon"
        else geom["coordinates"]
    )[0]
    pts = ring[:-1] if ring[0] == ring[-1] else ring
    lon, lat = (sum(pt[i] for pt in pts) / len(pts) for i in (0, 1))
    return lat, lon


def cambridge_options(features, source):
    """Aggregate in-service Cambridge meter spaces by block and tariff with space counts."""
    groups: dict[tuple, list[tuple[dict, float, float]]] = defaultdict(list)
    for feature in features:
        props = feature["properties"]
        if str(props.get("STATUS", "")).casefold() != "in service":
            continue
        key = (
            props.get("MATCHED_SEGMENT_ID") or props["SPACE_ID"],
            props.get("RATE"),
            props.get("MAX_TIME"),
            props.get("OPERATION_HOURS"),
        )
        lat, lon = _polygon_centroid(feature["geometry"])
        groups[key].append((props, lat, lon))

    for items in groups.values():
        props = items[0][0]
        count = len(items)
        avg_lat = round(sum(item[1] for item in items) / count, 6)
        avg_lon = round(sum(item[2] for item in items) / count, 6)
        where = (
            f"{count} meter spaces on this block · e.g. Space {props['SPACE_ID']}"
            if count > 1
            else f"Space {props['SPACE_ID']}"
        )
        max_min = parse_max_minutes(props.get("MAX_TIME"))
        yield dict(
            kind="meter",
            name=props.get("MATCHED_STREET") or "Meter space",
            city="Cambridge",
            point=[avg_lat, avg_lon],
            where=where,
            space_count=count,
            rule=" · ".join(
                str(v) for v in (props.get("MAX_TIME"), props.get("OPERATION_HOURS")) if v
            ),
            rate=props.get("RATE"),
            meter_schedule=meter_schedule(props.get("OPERATION_HOURS")),
            free_sunday=True,
            free_holidays=True,
            **({"max_minutes": max_min} if max_min is not None else {}),
            source=source,
            citation="Cambridge meter inventory",
        )


_BOSTON_DAY_MASKS = {
    "MON-SAT": [1, 2, 3, 4, 5, 6],
    "MON-FRI": [1, 2, 3, 4, 5],
    "SAT": [6],
    "SUN-SAT": [0, 1, 2, 3, 4, 5, 6],
    "SUN": [0],
}

_DIR_LABELS = {
    "N": "North side",
    "S": "South side",
    "E": "East side",
    "W": "West side",
    "NE": "NE side",
    "NW": "NW side",
    "SE": "SE side",
    "SW": "SW side",
}


def boston_pay_policy_schedule(pay_policy: str | None) -> tuple[list[dict] | None, int | None, bool]:
    """Parse Boston IPS pay_policy into (meter_schedule, max_minutes, free_sunday)."""
    if not (pay_policy or "").strip():
        return None, None, True
    schedule: list[dict] = []
    max_minutes: int | None = None
    includes_sunday = False
    for clause in pay_policy.split(","):
        clause = clause.strip()
        if not clause:
            continue
        match = re.match(
            rf"^{CLOCK}\s*-\s*{CLOCK}\s+([A-Z-]+)\s+\$[\d.]+\s+(\d+)$",
            clause,
            re.I,
        )
        if not match:
            return None, max_minutes, not includes_sunday
        days_key = match.group(7).upper()
        days = _BOSTON_DAY_MASKS.get(days_key)
        if not days:
            return None, max_minutes, not includes_sunday
        if 0 in days:
            includes_sunday = True
        start = _to_minutes(match.group(1), match.group(2), match.group(3))
        end = _to_minutes(match.group(4), match.group(5), match.group(6))
        if end == 0 and match.group(4) == "12" and match.group(6).lower() == "a":
            end = 1440
        schedule.append({"days": days, "window": [start, end]})
        mins = int(match.group(8))
        if 5 <= mins <= 840 and (max_minutes is None or mins < max_minutes):
            max_minutes = mins
    return (schedule or None), max_minutes, (not includes_sunday)


def boston_tow_away_closures(tow_away: str | None) -> list[dict]:
    """Parse Boston meter tow_away strings (e.g. '04:00PM-06:00PM MON-FRI') into closures."""
    if not (tow_away or "").strip():
        return []
    closures: list[dict] = []
    for clause in tow_away.split(","):
        match = re.match(rf"^\s*{CLOCK}\s*-\s*{CLOCK}\s+([A-Z-]+)\s*$", clause.strip(), re.I)
        if not match:
            continue
        days = _BOSTON_DAY_MASKS.get(match.group(7).upper())
        if not days:
            continue
        window = [
            _to_minutes(match.group(1), match.group(2), match.group(3)),
            _to_minutes(match.group(4), match.group(5), match.group(6)),
        ]
        for day in days:
            closures.append({"day": day, "months": [], "weeks": [], "window": window})
    return closures


def boston_options(features, source):
    """Aggregate active Boston meters by block, curb side, and policy."""
    groups: dict[tuple, list[tuple[dict, float, float]]] = defaultdict(list)
    for feature in features:
        props = feature["properties"]
        if str(props.get("STATUS", "")).casefold() != "in service":
            continue
        lon, lat = feature["geometry"]["coordinates"][:2]
        key = (
            # A nearby centerline may be a crossing street or a tunnel.
            props.get("STNAME"),
            props.get("BLOCK"),
            props.get("MATCHED_SEGMENT_ID") or props["SPACE_ID"],
            props.get("SIDE_OF_STREET") or "",
            props.get("PAY_POLICY") or "",
            props.get("TOW_AWAY") or "",
        )
        groups[key].append((props, lat, lon))

    for items in groups.values():
        props = items[0][0]
        count = len(items)
        avg_lat = round(sum(item[1] for item in items) / count, 6)
        avg_lon = round(sum(item[2] for item in items) / count, 6)
        side = _DIR_LABELS.get((props.get("SIDE_OF_STREET") or "").upper(), "")
        zones = {item.get("PAY_BY_PHONE_ZONE") for item, _, _ in items}
        zone = zones.pop() if len(zones) == 1 else None
        where_parts = [side] if side else []
        where_parts.append(
            f"{count} meters on this block" if count > 1 else f"Meter {props['SPACE_ID']}"
        )
        if zone:
            where_parts.append(f"Zone {zone}")
        m_sched, max_min, free_sunday = boston_pay_policy_schedule(props.get("PAY_POLICY"))
        closures = boston_tow_away_closures(props.get("TOW_AWAY"))
        rule_parts = [v for v in (props.get("MAX_TIME"), props.get("OPERATION_HOURS")) if v]
        rule_parts.append("Rates vary by zone ($1.25–$3.75/hr)")
        extra: dict = {}
        if m_sched:
            extra["meter_schedule"] = m_sched
        if max_min is not None:
            extra["max_minutes"] = max_min
        if closures:
            extra["closure"] = closures[0]
            extra["closures"] = closures
            extra["restrictions"] = f"Tow-away zone: {props['TOW_AWAY']}."
        yield dict(
            kind="meter",
            name=props.get("STNAME") or props.get("MATCHED_STREET") or "Boston meter",
            city="Boston",
            point=[avg_lat, avg_lon],
            where=" · ".join(where_parts),
            space_count=count,
            rule=" · ".join(rule_parts),
            free_sunday=free_sunday,
            free_holidays=True,
            **extra,
            source=source,
            citation="Boston BTD meter inventory",
        )


BROOKLINE_OVERNIGHT = [120, 360]


def brookline_limit_warning(props: dict) -> str | None:
    """Keep conflicting GIS limits visible without choosing a winner."""
    numeric = parse_max_minutes(props.get("MAX_TIME"))
    description = parse_max_minutes(props.get("RATE_DESC"))
    if numeric and description and numeric != description:
        return (
            f"Conflicting GIS limits ({description / 60:g} hr and {numeric / 60:g} hr). "
            "Check the posted maximum before parking."
        )
    return None


def brookline_options(features, source):
    """Aggregate active public Brookline meters by block and tariff."""
    groups: dict[tuple, list[tuple[dict, float, float]]] = defaultdict(list)
    for feature in features:
        props = feature["properties"]
        if props.get("PERMIT_ONLY") or str(props.get("STATUS", "")).casefold() != "in service":
            continue
        lon, lat = feature["geometry"]["coordinates"][:2]
        key = (
            props.get("MATCHED_SEGMENT_ID") or props.get("BLOCK") or props["SPACE_ID"],
            props.get("BLOCK"),
            props.get("RATE_DESC"),
            props.get("OPERATION_HOURS"),
            props.get("MAX_TIME"),
            props.get("RATE"),
        )
        groups[key].append((props, lat, lon))

    for items in groups.values():
        props = items[0][0]
        count = len(items)
        avg_lat = round(sum(item[1] for item in items) / count, 6)
        avg_lon = round(sum(item[2] for item in items) / count, 6)
        where = (
            f"{count} meter spaces on this block"
            if count > 1
            else f"Meter {props['SPACE_ID']}"
        )
        limit_warning = brookline_limit_warning(props)
        maximum = None if limit_warning else props.get("MAX_TIME")
        max_min = parse_max_minutes(maximum)
        m_sched = meter_schedule(props.get("OPERATION_HOURS"))
        yield dict(
            kind="meter",
            name=props.get("MATCHED_STREET") or "Brookline meter",
            city="Brookline",
            point=[avg_lat, avg_lon],
            where=where,
            space_count=count,
            rule=" · ".join(
                str(v) for v in (maximum, props.get("OPERATION_HOURS")) if v
            ),
            **({"limit_warning": limit_warning} if limit_warning else {}),
            rate=props.get("RATE"),
            meter_schedule=m_sched,
            free_sunday=True,
            free_holidays=True,
            # Brookline prohibits street parking >1 hr between 2:00 AM and 6:00 AM every night.
            permit_window=BROOKLINE_OVERNIGHT,
            restrictions="Townwide overnight street parking ban: no parking >1 hr 2:00 AM–6:00 AM.",
            **({"max_minutes": max_min} if max_min is not None else {}),
            source=source,
            citation="Brookline GIS meter inventory",
        )


def revere_options(streets, source):
    """Yield Revere visitor options for blocks with scheduled-only resident permits."""
    for feature in streets:
        props = feature["properties"]
        if props.get("PARKING_ACCESS") != "resident_permit_time_restricted":
            continue
        schedule = props.get("PERMIT_SCHEDULE")
        if not schedule:
            continue
        name = props.get("STNAME") or ""
        label = props.get("REVERE_RESTRICTION_LABEL") or ""
        if not name:
            continue
        geom = feature["geometry"]
        line = geom["coordinates"][0] if geom["type"] == "MultiLineString" else geom["coordinates"]
        a, b = line[(len(line) - 1) // 2], line[len(line) // 2]
        point = [round((a[i] + b[i]) / 2, 6) for i in (1, 0)]
        from_to = " to ".join(t for t in (props.get("FROM_STREET"), props.get("TO_STREET")) if t)
        location = " · ".join(t for t in (from_to, props.get("REVERE_COMMENTS")) if t)
        yield dict(
            kind="sunday",
            name=name,
            city="Revere",
            segment_id=f"revere:{props['REVERE_OBJECTID']}",
            point=point,
            anchor=name,
            anchor_type="block",
            where=f"{location or 'Block reference'} · check posted signs",
            rule=f"Resident permit required {label}",
            permit_schedule=schedule,
            free_holidays=bool(schedule.get("holidays_excluded")),
            source=source,
            citation="Revere Resident Parking GIS",
        )


def facility_options(features):
    for feature in features:
        p = feature["properties"]
        regs = p.get("PARKING_REGULATIONS") or ""
        special = p.get("SPECIAL_RESTRICTIONS")
        if special in ("No", "None", "N/A", ""):
            special = None
        # Assembly Row garages publish 0-3 hours free with a daily 5 a.m. reset.
        free = regs.startswith("0-3 hours free;")
        x, y = feature["geometry"]["coordinates"][:2]
        m_sched, free_sun, free_hol = facility_meter_schedule(p["MUNICIPALITY"], regs)
        max_min = parse_max_minutes(regs)
        extra: dict = {}
        if p["MUNICIPALITY"] == "Cambridge" and m_sched:
            # Read the maximum following each published payment window.
            spans = list(SPAN_FLEX.finditer(regs))
            if len(spans) > 1:
                max_min = None
                limits = []
                for span in spans:
                    limit = parse_max_minutes(regs[span.end():].split(";", 1)[0])
                    if limit:
                        limits.append({"window": time_window(span), "max_minutes": limit})
                if len(limits) == len(spans):
                    extra["stay_limits"] = limits
        if p["MUNICIPALITY"] == "Somerville":
            extra.update(daily_hours(regs))
        if m_sched:
            extra["meter_schedule"] = m_sched
        if free_sun:
            extra["free_sunday"] = True
        if free_hol:
            extra["free_holidays"] = True
        if max_min is not None:
            extra["max_minutes"] = max_min
        if free:
            extra["free_minutes"] = 180
            extra["reset_minute"] = 300
        extra.update(closure_hours(special))

        yield dict(
            kind="free" if free else "lot",
            name=p["NAME"],
            city=p["MUNICIPALITY"],
            point=[y, x],
            where=p.get("ADDRESS") or p["FACILITY_TYPE"],
            rule=regs or p["PUBLIC_ACCESS"],
            facility=p["FACILITY_ID"],
            facility_type=p.get("FACILITY_TYPE"),
            ownership_type=p.get("OWNERSHIP_TYPE"),
            operator=p.get("OPERATOR"),
            total_spaces=p.get("TOTAL_SPACES"),
            accessible_parking=p.get("ACCESSIBLE_PARKING"),
            ev_charging=p.get("EV_CHARGING"),
            snow_emergency=p.get("SNOW_EMERGENCY_PARKING"),
            restrictions=special,
            access=p["PUBLIC_ACCESS"],
            source=p.get("DETAILS_URL") or p.get("SOURCE_URL"),
            citation=p.get("SOURCE_TITLE") or "Official details",
            **extra,
        )
