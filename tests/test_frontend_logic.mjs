import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const arrival = require('../static/js/arrival.js');
const visitor = require('../static/js/visitor.js');

test('massachusettsHoliday detects fixed, floating, and Sunday-observed holidays', () => {
    assert.equal(arrival.massachusettsHoliday(2026, 1, 1), "New Year's Day");
    assert.equal(arrival.massachusettsHoliday(2026, 4, 20), "Patriots' Day");
    assert.equal(arrival.massachusettsHoliday(2026, 5, 25), 'Memorial Day');
    assert.equal(arrival.massachusettsHoliday(2026, 11, 26), 'Thanksgiving Day');
    // July 4, 2027 is a Sunday -> Monday July 5 is observed under MA law.
    assert.equal(arrival.massachusettsHoliday(2027, 7, 4), 'Independence Day');
    assert.equal(arrival.massachusettsHoliday(2027, 7, 5), 'Independence Day (observed)');
    assert.equal(arrival.massachusettsHoliday(2026, 8, 12), null);
});

test('somervilleExtraHoliday detects day after Thanksgiving across years', () => {
    assert.equal(arrival.somervilleExtraHoliday(2026, 11, 27), 'Day after Thanksgiving');
    assert.equal(arrival.somervilleExtraHoliday(2025, 11, 28), 'Day after Thanksgiving');
    assert.equal(arrival.somervilleExtraHoliday(2026, 11, 20), null);
});

test('parseArrival rejects spring-forward nonexistent Boston times', () => {
    // 2026-03-08 clocks spring forward from 01:59 EST to 03:00 EDT.
    assert.equal(arrival.parseArrival('2026-03-08T02:30'), null);
    const valid = arrival.parseArrival('2026-03-08T03:30');
    assert.ok(valid);
    assert.equal(valid.minute, 210);
    assert.equal(valid.day, 0);
});

test('municipal lots and meters detect Sunday, holiday, and off-hours free parking', () => {
    const cambridgeLot = {
        kind: 'lot',
        city: 'Cambridge',
        facility: 'cambridge:lot-5',
        rule: 'Payment required Monday-Saturday except holidays.',
        meter_schedule: [{ days: [1, 2, 3, 4, 5, 6], window: [480, 1320] }],
        free_sunday: true,
        free_holidays: true
    };
    const cambridgeGarage = {
        kind: 'lot',
        city: 'Cambridge',
        facility: 'cambridge:green-st-garage',
        rule: 'Open 24/7.'
    };
    const somervilleLot = {
        kind: 'lot',
        city: 'Somerville',
        facility: 'somerville:day-st-lot',
        rule: 'Metered parking, 3 hour limit, 8:00am-8:00pm',
        meter_schedule: [{ days: [1, 2, 3, 4, 5, 6], window: [480, 1200] }],
        free_sunday: true,
        free_holidays: true
    };

    const tuesdayNoon = arrival.parseArrival('2026-06-16T12:00');
    const tuesday9pm = arrival.parseArrival('2026-06-16T21:00');
    const sundayNoon = arrival.parseArrival('2026-06-21T12:00');
    const thanksgivingNoon = arrival.parseArrival('2026-11-26T12:00');

    assert.equal(visitor.noMeterFee(cambridgeLot, tuesdayNoon), false);
    assert.equal(visitor.noMeterFee(cambridgeLot, sundayNoon), true);
    assert.equal(visitor.noMeterFee(cambridgeLot, thanksgivingNoon), true);
    assert.equal(visitor.noMeterFee(cambridgeGarage, sundayNoon), false);
    assert.equal(visitor.noMeterFee(somervilleLot, tuesdayNoon), false);
    assert.equal(visitor.noMeterFee(somervilleLot, tuesday9pm), true);
    assert.equal(visitor.noMeterFee(somervilleLot, sundayNoon), true);
});

test('Somerville Holland St meter is free 8pm-12am and ineligible 12am-8am RPP', () => {
    const holland = {
        kind: 'meter',
        city: 'Somerville',
        name: 'Holland St',
        anchor: 'Irving St',
        rule: '8:00am-8:00pm, RPP 12:00am-8:00am',
        visitor_window: [480, 1200],
        permit_window: [0, 480],
        meter_schedule: [{ days: [1, 2, 3, 4, 5, 6], window: [480, 1200] }],
        sunday_permit_exception: true,
        free_sunday: true,
        free_holidays: true
    };
    const tue9pm = arrival.parseArrival('2026-06-16T21:00');
    const wed2am = arrival.parseArrival('2026-06-17T02:00');
    const sun2am = arrival.parseArrival('2026-06-21T02:00');

    assert.equal(visitor.visitorEligible(holland, tue9pm), true);
    assert.equal(visitor.noMeterFee(holland, tue9pm), true);
    assert.equal(visitor.visitorEligible(holland, wed2am), false);
    assert.equal(visitor.visitorEligible(holland, sun2am), true);
});

test('Medford Mon-Fri morning permit street is eligible on afternoons, Saturdays, and holidays', () => {
    const charnwood = {
        kind: 'sunday',
        city: 'Medford',
        name: 'Charnwood Road',
        rule: '7am - 7pm Monday - Friday. Saturday, Sunday & Holidays excluded',
        permit_schedule: { days: [1, 2, 3, 4, 5], window: [420, 1140], holidays_excluded: true },
        free_holidays: true
    };
    assert.equal(visitor.visitorEligible(charnwood, arrival.parseArrival('2026-06-16T10:00')), false);
    assert.equal(visitor.visitorEligible(charnwood, arrival.parseArrival('2026-06-16T20:00')), true);
    assert.equal(visitor.visitorEligible(charnwood, arrival.parseArrival('2026-06-20T10:00')), true); // Saturday
    assert.equal(visitor.visitorEligible(charnwood, arrival.parseArrival('2026-11-26T10:00')), true); // Thanksgiving
});

test('stayWarnings flags upcoming permit cutoffs, midnight lot closures, and too-short time limits', () => {
    const fossPark = {
        kind: 'lot',
        city: 'Somerville',
        facility: 'somerville:foss-park-lot',
        rule: '2 hour parking 8:00am-8:00pm, permit parking only 8:00pm-8:00am',
        visitor_window: [480, 1200],
        permit_window: [1200, 480],
        max_minutes: 120,
        closures: [{ day: 1, months: [4, 12], weeks: [], window: [0, 360] }]
    };
    const tue745pm = arrival.parseArrival('2026-06-16T19:45');
    const warn1 = visitor.stayWarnings(fossPark, tue745pm, 120);
    assert.equal(warn1.cutoffMinutes, 15);
    assert.ok(warn1.warnings.some(w => w.includes('Permit-only starts at 8pm')));

    const winterHillB = {
        kind: 'lot',
        city: 'Somerville',
        facility: 'somerville:winter-hill-lot-b',
        rule: 'Metered Parking, 3 hour limit, 8:00am-8:00pm',
        closures: [{ day: 1, months: [], weeks: [], window: [0, 360] }]
    };
    const sun1130pm = arrival.parseArrival('2026-06-21T23:30');
    const warn2 = visitor.stayWarnings(winterHillB, sun1130pm, 120);
    assert.equal(warn2.cutoffMinutes, 30);
    assert.ok(warn2.warnings.some(w => w.includes('Lot closure starts at 12am')));

    const shortMeter = {
        kind: 'meter',
        city: 'Cambridge',
        rule: '30 minute · 8:00AM-6:00PM',
        max_minutes: 30,
        meter_schedule: [{ days: [1, 2, 3, 4, 5, 6], window: [480, 1080] }]
    };
    const tueNoon = arrival.parseArrival('2026-06-16T12:00');
    const warn3 = visitor.stayWarnings(shortMeter, tueNoon, 120);
    assert.equal(warn3.tooShort, true);
    assert.ok(warn3.warnings.some(w => w.includes('30 min limit')));
});

test('Brookline overnight ban, Boston tow-away, and Revere multi-window permit schedules work', () => {
    const brooklineMeter = {
        kind: 'meter',
        city: 'Brookline',
        name: 'Harvard St',
        rate: '2.00',
        meter_schedule: [{ days: [1, 2, 3, 4, 5, 6], window: [480, 1200] }],
        permit_window: [120, 360],
        free_sunday: true,
        free_holidays: true
    };
    assert.equal(visitor.visitorEligible(brooklineMeter, arrival.parseArrival('2026-06-16T21:00')), true);
    assert.equal(visitor.noMeterFee(brooklineMeter, arrival.parseArrival('2026-06-16T21:00')), true);
    assert.equal(visitor.visitorEligible(brooklineMeter, arrival.parseArrival('2026-06-17T02:30')), false);
    const bkWarn = visitor.stayWarnings(brooklineMeter, arrival.parseArrival('2026-06-17T01:30'), 120);
    assert.ok(bkWarn.warnings.some(w => w.includes('Overnight ban starts at 2am')));

    const bostonTowMeter = {
        kind: 'meter',
        city: 'Boston',
        name: 'Boylston St',
        meter_schedule: [{ days: [1, 2, 3, 4, 5], window: [570, 960] }],
        closures: [{ day: 2, months: [], weeks: [], window: [960, 1080] }],
        free_sunday: true,
        free_holidays: true
    };
    assert.equal(visitor.visitorEligible(bostonTowMeter, arrival.parseArrival('2026-06-16T16:30')), false);
    const bosWarn = visitor.stayWarnings(bostonTowMeter, arrival.parseArrival('2026-06-16T15:30'), 120);
    assert.ok(bosWarn.warnings.some(w => w.includes('Tow-away starts at 4pm')));

    const revereDouble = {
        kind: 'sunday',
        city: 'Revere',
        name: 'Beach St',
        permit_schedule: { days: [0, 1, 2, 3, 4, 5, 6], windows: [[0, 360], [420, 720]], holidays_excluded: true },
        free_holidays: true
    };
    assert.equal(visitor.visitorEligible(revereDouble, arrival.parseArrival('2026-06-16T02:00')), false);
    assert.equal(visitor.visitorEligible(revereDouble, arrival.parseArrival('2026-06-16T09:00')), false);
    assert.equal(visitor.visitorEligible(revereDouble, arrival.parseArrival('2026-06-16T14:00')), true);
    assert.equal(visitor.visitorEligible(revereDouble, arrival.parseArrival('2026-11-26T09:00')), true); // Holiday
    // Off-hours resident-permit streets are filtered out by default unless opted in.
    assert.equal(visitor.visitorMatches(revereDouble, arrival.parseArrival('2026-06-16T14:00')), false);
    assert.equal(visitor.visitorMatches(revereDouble, arrival.parseArrival('2026-06-16T14:00'), true), true);
    assert.equal(visitor.visitorMatches(brooklineMeter, arrival.parseArrival('2026-06-16T14:00')), true);
});
