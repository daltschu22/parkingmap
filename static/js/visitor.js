// Visitor choices are attached to spaces, facilities, reference intersections or addresses.
const visitorLabels = {
    meter: 'Meter',
    limited: 'Time limit',
    free: '3h free',
    lot: 'Lot / garage',
    sunday: 'Permit off'
};
let visitorFilter = 'all';
let includePermitOffHours = false;
let visitorChoices = [];
let visitorListSize = 5;
let visitorLoaded = false;
let destination = null;
let destinationPin = null;
let radiusMiles = 1;
let searchMode = 'destination';
const parkingColors = { meter: '#0369a1', limited: '#087454', free: '#087454', lot: '#6944a3', sunday: '#475569' };

const visitorMarkers = typeof L !== 'undefined' && typeof map !== 'undefined' ? L.layerGroup().addTo(map) : null;
const visitorLabelLayer = typeof L !== 'undefined' && typeof map !== 'undefined' ? L.layerGroup().addTo(map) : null;
const visitorRenderer = typeof L !== 'undefined' ? L.canvas({ padding: 0.25, tolerance: 4 }) : null;
let lastMarkerSignature = '';
let autocompleteTimer = null;
let autocompleteActiveIndex = -1;

function _inWindow(minute, [start, end]) {
    return start < end ? minute >= start && minute < end : minute >= start || minute < end;
}

function _isPermitScheduleActive(schedule, local) {
    if (!schedule) return true;
    if (schedule.holidays_excluded && local.holiday) return false;
    if (Array.isArray(schedule.days) && !schedule.days.includes(local.day)) return false;
    if (Array.isArray(schedule.windows) && schedule.windows.length) {
        return schedule.windows.some(win => _inWindow(local.minute, win));
    }
    if (Array.isArray(schedule.window) && !_inWindow(local.minute, schedule.window)) return false;
    return true;
}

function minutesUntilWindowStart(minute, [start, end]) {
    if (_inWindow(minute, [start, end])) return 0;
    const diff = (start - minute + 1440) % 1440;
    return diff;
}

function shortTime(minutes) {
    const normalized = ((minutes % 1440) + 1440) % 1440;
    const hour = Math.floor(normalized / 60);
    const remainder = normalized % 60;
    return (hour % 12 || 12) + (remainder ? ':' + String(remainder).padStart(2, '0') : '') + (hour < 12 ? 'am' : 'pm');
}

function formatDuration(minutes) {
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    const rem = minutes % 60;
    return rem ? `${hours}h ${rem}m` : `${hours} hr`;
}

function isHolidayWaived(option, local) {
    if (!local) return null;
    if (option.city === 'Somerville') {
        if (option.free_holidays || option.sunday_permit_exception) {
            return local.somervilleHoliday || local.holiday || null;
        }
        return null;
    }
    if (option.free_holidays && local.holiday) return local.holiday;
    return null;
}

function noSundayMeterFee(option, local) {
    if (local.day !== 0) return false;
    if (option.free_sunday) return true;
    return option.kind === 'meter' && (option.city === 'Cambridge' || Boolean(option.sunday_permit_exception));
}

function noMeterFee(option, local) {
    const isMeteredOption = option.kind === 'meter' || Boolean(option.facility && option.meter_schedule);
    if (!isMeteredOption) return false;
    if (noSundayMeterFee(option, local)) return true;
    if (isHolidayWaived(option, local)) return true;
    if (option.meter_schedule) {
        return !option.meter_schedule.some(
            period => period.days.includes(local.day) && _inWindow(local.minute, period.window)
        );
    }
    return false;
}

function closureAppliesToDate(closure, day, month, week) {
    if (day !== closure.day) return false;
    if (closure.months?.length === 2) {
        const [startM, endM] = closure.months;
        const inSeason = startM <= endM
            ? month >= startM && month <= endM
            : month >= startM || month <= endM;
        if (!inSeason) return false;
    }
    if (closure.weeks?.length && !closure.weeks.includes(week)) return false;
    return true;
}

function optionClosures(option) {
    if (Array.isArray(option.closures) && option.closures.length) return option.closures;
    return option.closure ? [option.closure] : [];
}

function visitorEligible(option, local) {
    return !restrictionAt(option, local);
}

function restrictionAt(option, local) {
    if (/customer parking|park facility visitor parking only/i.test([option.access, option.rule].join(' '))) {
        return 'Restricted access';
    }
    if (option.kind === 'sunday') {
        const active = option.permit_schedule ? _isPermitScheduleActive(option.permit_schedule, local) : local.day !== 0;
        return active ? 'Permit-only' : null;
    }
    if (option.visitor_days && !option.visitor_days.includes(local.day)) return 'Outside visitor hours';
    const somervilleSuspension = Boolean(option.sunday_permit_exception) &&
        (local.day === 0 || Boolean(local.somervilleHoliday || local.holiday));
    if (!somervilleSuspension && option.permit_window && _inWindow(local.minute, option.permit_window)) {
        return option.city === 'Brookline' ? 'Overnight ban' : 'Permit-only';
    }
    // For anchored Somerville curb rules without an explicit later permit_window,
    // stay conservative outside published visitor hours unless permit enforcement is suspended.
    if (
        option.anchor &&
        option.visitor_window &&
        !_inWindow(local.minute, option.visitor_window) &&
        !option.permit_window &&
        !(somervilleSuspension && (option.kind === 'meter' || /permit|rpp/i.test(option.rule)))
    ) {
        return 'Outside visitor hours';
    }
    for (const closed of optionClosures(option)) {
        if (
            closureAppliesToDate(closed, local.day, local.month, local.week) &&
            _inWindow(local.minute, closed.window)
        ) {
            return option.kind === 'meter' ? 'Tow-away' : 'Lot closure';
        }
    }
    return null;
}

// Build one Boston clock per elapsed minute, shared by all results. Only inspect
// each option at its own boundaries, midnight, and daylight saving transitions.
let cachedStay;
function stayTimeline(local, horizon) {
    if (cachedStay?.start === local && cachedStay.horizon === horizon) return cachedStay;
    const toClock = typeof module !== 'undefined' && module.exports
        ? require('./arrival.js').localParkingTime : localParkingTime;
    const minutes = new Map();
    const transitions = [];
    let previous = local.minute;
    for (let elapsed = 1; elapsed < horizon; elapsed++) {
        const clock = toClock(new Date(local.date.getTime() + elapsed * 60000));
        const event = { elapsed, clock };
        if (!minutes.has(clock.minute)) minutes.set(clock.minute, []);
        minutes.get(clock.minute).push(event);
        if (clock.minute !== previous + 1) transitions.push(event);
        previous = clock.minute;
    }
    cachedStay = { start: local, horizon, minutes, transitions };
    return cachedStay;
}

function stayWarnings(option, local, plannedMinutes = 0) {
    const warnings = [];
    const horizon = plannedMinutes || 60;
    const timeline = stayTimeline(local, horizon);
    const events = new Set(timeline.transitions);
    function include(minute) {
        for (const event of timeline.minutes.get(minute) || []) events.add(event);
    }
    include(option.permit_window?.[0]);
    include(option.visitor_window?.[1]);
    include(option.permit_schedule?.window?.[0]);
    for (const win of option.permit_schedule?.windows || []) include(win[0]);
    for (const closed of optionClosures(option)) include(closed.window[0]);
    for (const period of option.meter_schedule || []) include(period.window[0]);
    for (const limit of option.stay_limits || []) include(limit.window[0]);
    include(option.reset_minute);
    const freeAtArrival = noMeterFee(option, local);
    let paymentWarning = '';
    let cutoffMinutes = null;
    for (const { elapsed, clock } of [...events].sort((a, b) => a.elapsed - b.elapsed)) {
        const when = `at ${shortTime(clock.minute)} (in ${formatDuration(elapsed)})`;
        const reason = restrictionAt(option, clock);
        if (reason) {
            cutoffMinutes = elapsed;
            const label = reason === 'Outside visitor hours' ? 'Visitor hours end' : reason + ' starts';
            warnings.push(`${label} ${when}`);
            break;
        }
        if (!paymentWarning && freeAtArrival && !noMeterFee(option, clock)) {
            paymentWarning = option.meter_schedule
                ? `Paid hours start ${when}. Check the meter for the stay limit.`
                : `Fee waiver ends ${when}. Payment hours are unconfirmed.`;
        }
        if (clock.minute === option.reset_minute) {
            paymentWarning = `Garage charges reset ${when}. The free period does not carry over.`;
        }
    }
    if (paymentWarning) warnings.push(paymentWarning);
    if (option.limit_warning) warnings.push(option.limit_warning);
    const currentLimit = option.stay_limits?.find(p => _inWindow(local.minute, p.window));
    const limit = currentLimit?.max_minutes ?? option.max_minutes;
    const tooShort = Boolean(limit && plannedMinutes > limit && !freeAtArrival);
    if (tooShort) {
        const changes = currentLimit && option.stay_limits.some(p =>
            p.max_minutes !== limit && timeline.minutes.has(p.window[0]));
        warnings.push(changes
            ? `The ${formatDuration(limit)} limit changes at ${shortTime(currentLimit.window[1])}. Check the posted terms for your stay.`
            : `${formatDuration(limit)} limit — shorter than your ${formatDuration(plannedMinutes)} stay`);
    }
    if (option.free_minutes && plannedMinutes > option.free_minutes && !paymentWarning) {
        warnings.push(`Charges apply after the first ${formatDuration(option.free_minutes)}.`);
    }
    return { warnings, tooShort, cutoffMinutes };
}

function visitorLabel(option) {
    if (option.kind === 'meter' && option.anchor) return 'Meter zone';
    const time = option.kind === 'limited' && option.rule.match(/^(\d+|½)\s*[- ]?(hours?|hrs?|h|mins?|minutes?)/i);
    if (time) return time[1] + (time[2].toLowerCase().startsWith('min') ? ' min' : 'h') + ' limit';
    return visitorLabels[option.kind];
}

function visitorLayerVisible(key) {
    if (destination && key === 'public-facilities') return false;
    if (visitorFilter === 'all') return true;
    if (key === 'meters') return visitorFilter === 'meter';
    // Free results have their own labeled pins. A generic facility layer mixes tariffs.
    return key === 'public-facilities' && visitorFilter === 'lot';
}

function visitorMatches(option, local, allowPermitOffHours = includePermitOffHours) {
    if (option.kind === 'sunday' && !allowPermitOffHours) return false;
    return visitorFilter === 'all' ||
        option.kind === visitorFilter ||
        (visitorFilter === 'lot' && Boolean(option.facility)) ||
        (visitorFilter === 'free' && noMeterFee(option, local));
}

function parkingLocationName(option) {
    return option.anchor_type === 'address' ? 'Near ' + option.anchor : option.name;
}

function parkingLocationNote(option) {
    if (option.kind === 'sunday' && option.anchor_type === 'address') {
        return 'The Sunday exception applies in front of the listed address. Follow signs for other curb restrictions.';
    }
    if (option.anchor_type === 'address') {
        return 'The pin marks the address. The city gives no start or end for this zone. Use the posted signs to identify the spaces it covers.';
    }
    if (option.anchor_type === 'street') {
        return 'This point locates the street. The listed permit restriction is suspended for this arrival time. Use posted signs to confirm a legal space.';
    }
    if (option.anchor_type === 'block') {
        return 'This point identifies the mapped block. Confirm the curb and any other restrictions on the posted signs.';
    }
    if (option.section_traces) {
        return 'The line shows the approximate signed stretch on the listed side. Check its boundaries on the posted signs.';
    }
    if (option.anchor) {
        return 'The pin marks the reference intersection. Follow the listed curb description and signs to locate the spaces.';
    }
    if (option.facility) return 'Use the signed public spaces in this facility. Space availability is not live.';
    return option.space_count > 1
        ? `This pin summarizes ${option.space_count} mapped meter spaces on this block. Zoom in to inspect individual space outlines.`
        : 'The marker identifies a mapped meter space. Check its posted terms.';
}

function sundayNote(option, local) {
    const holidayName = isHolidayWaived(option, local);
    if (noSundayMeterFee(option, local)) {
        return 'No meter payment on Sunday. Check posted signs for other curb or lot rules.';
    }
    if (holidayName && noMeterFee(option, local)) {
        return `No meter payment on ${holidayName}. Check posted signs for other rules.`;
    }
    if (noMeterFee(option, local)) {
        return 'Arrival is outside published payment hours. Other curb or lot rules still apply.';
    }
    if (option.kind === 'sunday') {
        if (holidayName) return `Permit enforcement is suspended for ${holidayName}. Other posted limits still apply.`;
        return local.day === 0 && option.city !== 'Revere'
            ? 'Sunday resident-permit enforcement is suspended here. Other posted limits still apply.'
            : `Arrival is outside ${option.city || 'municipal'}’s published permit-enforcement hours for this street. Check posted signs.`;
    }
    if ((local.day === 0 || holidayName) && option.sunday_permit_exception) {
        return holidayName
            ? `Resident-permit enforcement is suspended for ${holidayName}. Other posted limits still apply.`
            : 'Sunday resident-permit enforcement is suspended here. Other posted limits still apply.';
    }
    if (option.sunday_permit_exception) return 'Somerville suspends resident-permit enforcement on Sundays and holidays.';
    return '';
}

function mapRule(option, local) {
    const holidayName = isHolidayWaived(option, local);
    if (noSundayMeterFee(option, local)) return 'No Sunday fee';
    if (holidayName && noMeterFee(option, local)) return 'Holiday · no fee';
    if (noMeterFee(option, local)) return 'Outside paid hours';
    if (option.kind === 'sunday') {
        if (holidayName) return 'Holiday permit off';
        return local.day === 0 ? 'Sunday permit off' : 'Permit off-hours';
    }
    if ((local.day === 0 || holidayName) && option.sunday_permit_exception && option.visitor_window &&
        !_inWindow(local.minute, option.visitor_window)) {
        return holidayName ? 'Holiday permit off' : 'Sunday permit off';
    }
    if (option.kind === 'meter' && option.rate) {
        const rateStr = typeof formatMeterRate === 'function'
            ? formatMeterRate(option.rate).replace('/hour', '/hr')
            : `$${option.rate}/hr`;
        return 'Meter · ' + rateStr;
    }
    if (option.kind === 'free') return 'First 3 hours free';
    if (option.kind === 'lot') return /metered/i.test(option.rule) ? 'Metered lot' : 'Public lot / garage';
    return visitorLabel(option);
}

function mapPoint(option) {
    // Place the label on the matched side. Driving directions still use the published reference.
    const line = option.section_traces?.[0];
    if (!line) return option.point;
    const first = line[Math.floor((line.length - 1) / 2)];
    const next = line[Math.floor(line.length / 2)];
    return [(first[0] + next[0]) / 2, (first[1] + next[1]) / 2];
}

function clearDestination() {
    if (destination) {
        const url = new URL(location.href);
        for (const param of ['destination', 'city', 'lat', 'lng']) url.searchParams.delete(param);
        history.replaceState(null, '', url);
    }
    destination = null;
    radiusMiles = 1;
    if (destinationPin) destinationPin.remove();
    destinationPin = null;
    document.getElementById('destination-context').hidden = true;
    updateEvidenceRendering();
    visitorListSize = 5;
    renderVisitorChoices();
}

function focusDestination(result) {
    clearStreetSelection();
    clearDestination();
    destination = result;
    const url = new URL(location.href);
    url.searchParams.set('destination', result.name);
    url.searchParams.set('city', result.city);
    url.searchParams.set('lat', Number(result.point[0]).toFixed(6));
    url.searchParams.set('lng', Number(result.point[1]).toFixed(6));
    history.replaceState(null, '', url);
    setSuggestionsOpen(false);
    document.getElementById('search-input').value = result.name + ', ' + result.city;
    document.getElementById('clear-search-btn').hidden = false;
    document.getElementById('destination-context').hidden = false;
    document.getElementById('center-destination').textContent = 'Destination · ' + result.name + ', ' + result.city;
    setAppStatus('');
    destinationPin = L.marker(result.point, {
        title: 'Destination: ' + result.name,
        alt: 'Destination: ' + result.name,
        zIndexOffset: 1000,
        icon: L.divIcon({
            className: 'destination-marker',
            html: '<span aria-hidden="true">◎</span>',
            iconSize: [28, 28],
            iconAnchor: [14, 14]
        })
    }).addTo(map);
    updateEvidenceRendering();
    map.setView(result.point, 16, { animate: false });
    if (isMobile()) setPanelExpanded(true);
    renderVisitorChoices();
}

function setSuggestionsOpen(open) {
    window.clearTimeout(autocompleteTimer);
    autocompleteActiveIndex = -1;
    const input = document.getElementById('search-input');
    const box = document.getElementById('search-results');
    input.removeAttribute('aria-activedescendant');
    input.setAttribute('aria-expanded', String(open));
    box.hidden = !open;
    if (!open) {
        box.replaceChildren();
        return;
    }
    if (isMobile()) setPanelExpanded(true);
    [...box.children].forEach((button, index) => {
        button.id = 'suggestion-' + index;
        button.setAttribute('role', 'option');
        button.setAttribute('aria-selected', 'false');
        button.tabIndex = -1;
    });
}

function renderDestinationSuggestions(results) {
    const box = document.getElementById('search-results');
    box.replaceChildren();
    autocompleteActiveIndex = -1;
    for (const [index, result] of results.entries()) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'search-result-button';
        button.dataset.suggestionIndex = String(index);
        button.innerHTML = `<span><strong class="search-result-name">${escapeHtml(result.name)}</strong>
            <span class="search-result-city">${escapeHtml([result.address, result.city].filter(Boolean).join(' · '))}</span></span>
            <span class="search-result-count">${escapeHtml(result.kind)}</span>`;
        button.addEventListener('click', () => focusDestination(result));
        box.append(button);
    }
    setSuggestionsOpen(results.length > 0);
}

function scheduleAutocomplete(rawValue) {
    setSuggestionsOpen(false);
    const query = (rawValue || '').trim();
    if (query.length < 2) return;
    const version = searchRequestVersion;
    autocompleteTimer = window.setTimeout(async () => {
        if (version !== searchRequestVersion) return;
        const signal = typeof nextSearchSignal === 'function' ? nextSearchSignal() : undefined;
        try {
            if (searchMode === 'street') {
                const data = await fetchJson(`/api/streets/search?view=summary&q=${encodeURIComponent(query)}`, { signal });
                if (version !== searchRequestVersion) return;
                const sorted = (data.results || [])
                    .toSorted((a, b) => a.municipality.localeCompare(b.municipality) || a.name.localeCompare(b.name))
                    .slice(0, 8);
                renderSearchResults(sorted, true);
            } else {
                const { results } = await fetchJson('/api/destinations?q=' + encodeURIComponent(query), { signal });
                if (version !== searchRequestVersion) return;
                renderDestinationSuggestions(results || []);
            }
        } catch (_err) {
            // Silently ignore transient autocomplete errors; explicit Search still shows errors.
        }
    }, 180);
}

function handleAutocompleteKeydown(event) {
    if (event.isComposing || event.keyCode === 229) return false;
    const box = document.getElementById('search-results');
    if (!box || box.hidden) return false;
    const buttons = [...box.querySelectorAll('.search-result-button')];
    if (!buttons.length) return false;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        const delta = event.key === 'ArrowDown' ? 1 : -1;
        autocompleteActiveIndex = autocompleteActiveIndex < 0 && delta < 0 ? buttons.length - 1
            : (autocompleteActiveIndex + delta + buttons.length) % buttons.length;
        buttons.forEach((btn, idx) => {
            btn.classList.toggle('is-active', idx === autocompleteActiveIndex);
            btn.setAttribute('aria-selected', String(idx === autocompleteActiveIndex));
        });
        event.currentTarget.setAttribute('aria-activedescendant', buttons[autocompleteActiveIndex].id);
        buttons[autocompleteActiveIndex].scrollIntoView({ block: 'nearest' });
        return true;
    }
    if (event.key === 'Enter' && autocompleteActiveIndex >= 0 && buttons[autocompleteActiveIndex]) {
        event.preventDefault();
        buttons[autocompleteActiveIndex].click();
        return true;
    }
    return false;
}

async function searchForDestination(query) {
    const version = ++searchRequestVersion;
    clearDestination();
    searchResultStreetKeys.clear();
    clearStreetSelection();
    document.getElementById('empty-state').hidden = true;
    if (isMobile()) setPanelExpanded(true);
    setSuggestionsOpen(false);
    if (query.length < 2) {
        setAppStatus('Enter an address or a place name.', true);
        return;
    }
    setAppStatus('Finding your destination…');
    const signal = typeof nextSearchSignal === 'function' ? nextSearchSignal() : undefined;
    try {
        const { results } = await fetchJson('/api/destinations?q=' + encodeURIComponent(query), { signal });
        if (version !== searchRequestVersion) return;
        if (!results.length) {
            if (!/^\d/.test(query)) return searchStreets(query, true);
            setAppStatus('Address not found. Try the street number, street, and city in Boston, Brookline, Cambridge, Medford, Revere, or Somerville.', true);
            return;
        }
        if (results.length === 1) {
            focusDestination(results[0]);
            return;
        }
        renderDestinationSuggestions(results);
        setAppStatus('Choose your destination to see parking nearby.');
    } catch (error) {
        if (error?.name !== 'AbortError' && version === searchRequestVersion) {
            setAppStatus('Destination search could not load. Please try again.', true);
        }
    }
}

function openParkingOption(option, recenter = true) {
    ++detailRequestVersion;
    ++searchRequestVersion;
    if (typeof abortActiveDetail === 'function') abortActiveDetail();
    if (typeof abortActiveSearch === 'function') abortActiveSearch();
    searchResultStreetKeys.clear();
    selectStreet(null);
    setSuggestionsOpen(false);
    setAppStatus('');
    if (recenter) map.setView(mapPoint(option), Math.max(map.getZoom(), 17), { animate: false });
    const parkingPoint = encodeURIComponent(option.point.join(','));
    const walkTo = destination ? encodeURIComponent(destination.point.join(',')) : '';
    const reference = option.anchor_type || 'intersection';
    const local = arrivalClock();
    const restriction = restrictionAt(option, local);
    if (restriction) {
        const rows = [
            ['Access', option.access],
            ['Rule', option.rule],
            ['Restrictions', option.restrictions],
            ['Source', option.citation, option.source]
        ];
        document.getElementById('street-details').innerHTML = `
            <article class="parking-answer parking-answer--restricted">
                <p class="answer-location">${escapeHtml(option.name)} · ${escapeHtml(option.city)}</p>
                <h3 class="answer-title">${escapeHtml(restriction)} at arrival</h3>
                ${renderDetailRows(rows)}
            </article>`;
        showSelectionPanel(false, recenter);
        refreshTimedDetail = () => openParkingOption(option, false);
        return;
    }
    const planned = typeof stayMinutes === 'function' ? stayMinutes() : 0;
    const stayCheck = stayWarnings(option, local, planned);
    const source = safeExternalUrl(option.source);
    const rate = option.rate && !noMeterFee(option, local) ? formatMeterRate(option.rate) : '';
    const note = sundayNote(option, local);
    const warningsHtml = stayCheck.warnings.length
        ? `<div class="stay-warnings">${stayCheck.warnings.map(w => `<p class="stay-warning">${escapeHtml(w)}</p>`).join('')}</div>`
        : '';

    if (option.facility) {
        const spaces = option.total_spaces !== null && option.total_spaces !== undefined
            ? String(option.total_spaces)
            : 'Not listed';
        const rows = [
            ['Parking rules', option.rule],
            ['Public access', option.access],
            ['Operator', option.operator],
            ['Accessible parking', option.accessible_parking],
            ['EV charging', option.ev_charging],
            ['Special restrictions', option.restrictions],
            ['Snow emergency', option.snow_emergency]
        ];
        document.getElementById('street-details').innerHTML = `
            <article class="parking-answer parking-answer--facility">
                <p class="answer-eyebrow">${escapeHtml(mapRule(option, local))} · ${escapeHtml(option.city)}</p>
                <p class="answer-location">${escapeHtml(option.where)}</p>
                <h3 class="answer-title">${escapeHtml(option.name)}</h3>
                ${warningsHtml}
                ${note ? `<p class="answer-summary">${escapeHtml(note)}</p>` : ''}
                <p class="answer-summary">${escapeHtml(option.rule)}</p>
                ${renderFacts([
                    ['Type', option.facility_type || 'Parking'],
                    ['Spaces', spaces],
                    ['Access', option.ownership_type || 'Public']
                ])}
                <p class="answer-freshness">${escapeHtml(parkingLocationNote(option))}</p>
                <div class="answer-actions">
                    <a class="answer-action answer-action--primary" href="https://www.google.com/maps/dir/?api=1&amp;destination=${parkingPoint}" target="_blank" rel="noopener noreferrer">Directions to parking</a>
                    ${walkTo ? `<a class="answer-action" href="https://www.google.com/maps/dir/?api=1&amp;travelmode=walking&amp;origin=${parkingPoint}&amp;destination=${walkTo}" target="_blank" rel="noopener noreferrer">Walk to destination</a>` : ''}
                    ${source ? `<a class="answer-action" href="${escapeHtml(source)}" target="_blank" rel="noopener noreferrer">Official details</a>` : ''}
                </div>
            </article>
            <details class="answer-details"><summary>Facility details</summary><div class="answer-detail-body">${renderDetailRows(rows)}</div></details>`;
    } else {
        const facts = [];
        if (option.space_count > 1) facts.push(['Block spaces', `${option.space_count} active`]);
        if (option.max_minutes) facts.push(['Max stay', formatDuration(option.max_minutes)]);
        if (option.rate) facts.push(['Rate', noMeterFee(option, local) ? 'No fee at arrival' : formatMeterRate(option.rate)]);
        document.getElementById('street-details').innerHTML = `
            <article class="parking-answer">
                <p class="answer-eyebrow">${escapeHtml(mapRule(option, local))} · ${escapeHtml(option.city)}</p>
                <h3 class="answer-title">${escapeHtml(parkingLocationName(option))}</h3>
                <p class="answer-location">${escapeHtml(option.where)}</p>
                ${warningsHtml}
                ${note ? `<p class="answer-summary">${escapeHtml(note)}</p>` : ''}
                <p class="answer-summary">${note && (local.day === 0 || noMeterFee(option, local)) && option.kind !== 'sunday' ? 'Regular schedule · ' : ''}${escapeHtml([rate, option.rule].filter(Boolean).join(' · '))}</p>
                ${option.access ? `<p class="answer-summary">${escapeHtml(option.access)}</p>` : ''}
                ${option.restrictions ? `<p class="answer-summary">${escapeHtml(option.restrictions)}</p>` : ''}
                ${facts.length ? renderFacts(facts) : ''}
                <p class="answer-freshness">${escapeHtml(parkingLocationNote(option))}</p>
                <div class="answer-actions">
                    <a class="answer-action answer-action--primary" href="https://www.google.com/maps/dir/?api=1&amp;destination=${parkingPoint}" target="_blank" rel="noopener noreferrer">${option.anchor ? `Directions to ${reference}` : 'Directions to parking'}</a>
                    ${walkTo ? `<a class="answer-action" href="https://www.google.com/maps/dir/?api=1&amp;travelmode=walking&amp;origin=${parkingPoint}&amp;destination=${walkTo}" target="_blank" rel="noopener noreferrer">Walk to destination</a>` : ''}
                    ${source ? `<a class="answer-action" href="${escapeHtml(source)}" target="_blank" rel="noopener noreferrer">${escapeHtml(option.citation)}</a>` : ''}
                </div>
            </article>`;
    }

    showSelectionPanel(false, recenter);
    refreshTimedDetail = () => openParkingOption(option, false);
}

function drawVisitorMap(inView, local) {
    if (!visitorMarkers || !visitorLabelLayer) return;
    const detail = map.getZoom() >= 16;
    const signature = `${detail ? '1' : '0'}:${local.day}:${inView.map(o => o.optionId).join(';')}`;
    if (signature !== lastMarkerSignature) {
        lastMarkerSignature = signature;
        visitorMarkers.clearLayers();
        for (const option of inView) {
            const color = parkingColors[option.kind];
            const point = mapPoint(option);
            const select = () => openParkingOption(option);
            for (const trace of option.section_traces || []) {
                L.polyline(trace, {
                    renderer: visitorRenderer,
                    bubblingMouseEvents: false,
                    color,
                    weight: detail ? 6 : 4,
                    opacity: 0.95,
                    lineCap: 'butt'
                }).on('click', select).addTo(visitorMarkers);
            }
            const reference = Boolean(option.anchor && !option.section_traces);
            if (!option.section_traces || !detail) {
                L.circleMarker(point, {
                    renderer: visitorRenderer,
                    bubblingMouseEvents: false,
                    radius: detail ? 6 : 4,
                    color: reference ? color : '#fff',
                    weight: reference ? 3 : 1.5,
                    fillColor: reference ? '#fff' : color,
                    fillOpacity: 1
                }).on('click', select).addTo(visitorMarkers);
            }
        }
    }

    visitorLabelLayer.clearLayers();
    const placed = [];
    const named = new Set();
    const size = map.getSize();
    const origin = map.getContainer().getBoundingClientRect();
    const controls = [...document.querySelectorAll('.parking-filter-bar, .leaflet-control-zoom, .map-evidence-key, .map-panel-button')]
        .map(el => el.getBoundingClientRect()).filter(rect => rect.width && rect.height)
        .map(rect => ({ x: rect.left - origin.left, y: rect.top - origin.top, w: rect.width, h: rect.height }));

    // Give different street names space first. Keep a point or trace for every result.
    const firstPerName = inView.filter(option => {
        const key = option.city + '|' + option.name;
        if (named.has(key)) return false;
        named.add(key);
        return true;
    });
    const labelWidth = 146, labelHeight = 50;
    for (const option of new Set([...firstPerName, ...inView])) {
        const point = mapPoint(option);
        const p = map.latLngToContainerPoint(point);
        const left = p.x - labelWidth / 2;
        const top = [p.y - labelHeight - 6, p.y + 6].find(y =>
            left >= 0 && left + labelWidth <= size.x && y >= 0 && y + labelHeight <= size.y &&
            ![...controls, ...placed].some(box =>
                left < box.x + box.w + 2 && left + labelWidth + 2 > box.x &&
                y < box.y + box.h + 2 && y + labelHeight + 2 > box.y
            )
        );
        if (top === undefined) continue;
        placed.push({ x: left, y: top, w: labelWidth, h: labelHeight });
        const side = option.where.match(/^(North|South|West|East|NW|NE|SW|SE|Both) side/i)?.[1];
        const evidence = option.section_traces
            ? (side === 'Both' ? 'both sides' : side + ' side')
            : (option.space_count > 1 ? `${option.space_count} spaces` : (option.anchor ? 'near ' + option.anchor : ''));
        const label = mapRule(option, local);
        const extra = label.includes('permit off') || noMeterFee(option, local)
            ? evidence
            : (option.visitor_window?.map(shortTime).join('–') || evidence);
        const streetName = parkingLocationName(option).replace(/^Massachusetts Ave(nue)?$/i, 'Mass Ave');
        L.marker(point, {
            icon: L.divIcon({
                className: 'visitor-pin ' + option.kind + (top > p.y ? ' pin-below' : ''),
                html: `<span class="pin-card"><strong>${escapeHtml(streetName)}</strong>
                    <span>${escapeHtml(label)}</span>${extra ? `<small>${escapeHtml(extra)}</small>` : ''}</span>`,
                iconSize: [labelWidth, labelHeight],
                iconAnchor: [labelWidth / 2, p.y - top]
            }),
            title: [option.name, label, option.where, option.rule].join(' · '),
            alt: option.name + ' · ' + label,
            zIndexOffset: 150
        }).on('click', () => openParkingOption(option)).addTo(visitorLabelLayer);
    }
}

function renderVisitorChoices() {
    if (!visitorLoaded) return;
    const bounds = map.getBounds();
    const center = destination ? L.latLng(destination.point) : selectedStreetLayer?.getBounds().getCenter() || map.getCenter();
    const local = arrivalClock();
    const planned = typeof stayMinutes === 'function' ? stayMinutes() : 0;

    const evaluated = visitorChoices
        .filter(option => visitorMatches(option, local))
        .filter(option => visitorEligible(option, local))
        .map(option => {
            const check = stayWarnings(option, local, planned);
            const penalty = check.tooShort || check.cutoffMinutes !== null ? 1 : (option.limit_warning ? 0.5 : 0);
            return { option, check, penalty, distance: center.distanceTo(mapPoint(option)) };
        })
        .sort((a, b) => (a.penalty - b.penalty) || (a.distance - b.distance));

    const nearbyItems = evaluated.filter(item => !destination || item.distance <= radiusMiles * 1609.344);
    const inViewItems = nearbyItems.filter(({ option }) =>
        bounds.contains(mapPoint(option)) ||
        option.section_traces?.some(line => bounds.intersects(L.latLngBounds(line)))
    );
    const rows = destination ? nearbyItems : inViewItems;
    drawVisitorMap(inViewItems.map(item => item.option), local);

    const nearest = !destination && !inViewItems.length && nearbyItems[0]?.option;
    const noOpts = document.getElementById('map-no-options');
    if (noOpts) noOpts.hidden = inViewItems.length > 0;
    for (const id of ['nearest-parking', 'map-nearest-parking']) {
        const button = document.getElementById(id);
        if (!button) continue;
        button.hidden = !nearest;
        button.onclick = nearest ? () => {
            map.setView(mapPoint(nearest), 17);
            if (isMobile()) setPanelExpanded(false);
        } : null;
    }

    const status = document.getElementById('parking-list-status');
    status.textContent = inViewItems.length
        ? (selectedStreetLayer ? 'Closest to this block · posted hours apply' : 'Closest to map center · for your arrival')
        : 'No documented visitor options in this view. Zoom out or search another destination.';
    if (destination) {
        status.textContent = rows.length
            ? `Nearest options within ${radiusMiles} mi · straight-line distance for your arrival`
            : `No documented ${visitorFilter === 'all' ? 'visitor parking' : visitorLabels[visitorFilter]} options within ${radiusMiles} mi of this destination.`;
    }
    document.getElementById('expand-distance').hidden = !destination || radiusMiles >= 3 || rows.length >= visitorListSize;

    // Only mention Somerville's Sunday/holiday suspension when Somerville is the destination or dominates the view.
    const somervilleFocus = destination
        ? destination.city === 'Somerville'
        : inViewItems.filter(({ option }) => option.city === 'Somerville').length > inViewItems.length / 2;
    if ((local.day === 0 || local.somervilleHoliday) && somervilleFocus) {
        status.textContent += local.somervilleHoliday
            ? ` · Somerville suspends permits & meters for ${local.somervilleHoliday}.`
            : ' · Somerville suspends resident-permit & meter enforcement on Sundays.';
    } else if (local.holiday) {
        status.textContent += ` · ${local.holiday}: municipal meter & permit holiday rules applied where published.`;
    }
    if (visitorFilter === 'free' && rows.length) {
        status.textContent += ' · Free garage periods, municipal lots & meters outside paid hours';
    }

    const list = document.getElementById('parking-options');
    list.replaceChildren();
    for (const { option, check } of rows.slice(0, visitorListSize)) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'parking-option' + (check.warnings.length ? ' has-warning' : '');
        const miles = center.distanceTo(mapPoint(option)) / 1609.344;
        const distance = miles < 0.1 ? 'Under 0.1 mi' : miles.toFixed(1) + ' mi';
        const baseRule = option.kind === 'free'
            ? 'First 3 hours free · daily reset at 5 a.m.'
            : [option.rate && !noMeterFee(option, local) ? formatMeterRate(option.rate) : '', option.rule]
                .filter(Boolean)
                .join(' · ');
        const warningHtml = check.warnings.length
            ? `<span class="option-warning">${escapeHtml(check.warnings[0])}</span>`
            : '';
        button.innerHTML = `<span class="option-line"><strong>${escapeHtml(parkingLocationName(option))}</strong><span class="visitor-tag ${option.kind}">${escapeHtml(mapRule(option, local))}</span></span>
            <span class="option-place">${distance} · ${escapeHtml(option.city)} · ${escapeHtml(option.where)}</span>
            ${warningHtml}
            <span class="option-rule">${escapeHtml(baseRule)}</span>
            ${destination && option.restrictions ? `<span class="option-rule">${escapeHtml(option.restrictions)}</span>` : ''}`;
        button.addEventListener('click', () => openParkingOption(option));
        list.append(button);
    }
    document.getElementById('more-parking').hidden = rows.length <= visitorListSize;
}

if (typeof document !== 'undefined') {
    document.addEventListener('DOMContentLoaded', async () => {
        document.querySelectorAll('[data-search-mode]').forEach(button => {
            button.addEventListener('click', () => {
                if (button.dataset.searchMode === searchMode) return;
                searchMode = button.dataset.searchMode;
                if (searchMode === 'street') void loadStreets();
                clearSearch({ resetView: false });
                document.querySelectorAll('[data-search-mode]').forEach(item =>
                    item.setAttribute('aria-pressed', String(item === button)));
                const input = document.getElementById('search-input');
                input.placeholder = searchMode === 'street' ? 'Street + city' : 'Where are you going?';
                document.getElementById('search-label').textContent = searchMode === 'street'
                    ? 'Street and city'
                    : 'Destination address or place name';
                input.focus();
            });
        });
        document.getElementById('center-destination').addEventListener('click', () => {
            if (!destination) return;
            clearStreetSelection();
            map.setView(destination.point, 16);
            renderVisitorChoices();
        });
        document.getElementById('expand-distance').addEventListener('click', () => {
            radiusMiles = 3;
            renderVisitorChoices();
        });

        const params = new URLSearchParams(window.location.search);
        const permitToggle = document.getElementById('include-permit-offhours');
        includePermitOffHours = params.get('permit_offhours') === '1';
        if (permitToggle) {
            permitToggle.checked = includePermitOffHours;
            permitToggle.addEventListener('change', () => {
                includePermitOffHours = permitToggle.checked;
                visitorListSize = 5;
                const url = new URL(location.href);
                if (includePermitOffHours) url.searchParams.set('permit_offhours', '1');
                else url.searchParams.delete('permit_offhours');
                history.replaceState(null, '', url);
                renderVisitorChoices();
                if (typeof updateMapEvidenceKey === 'function') updateMapEvidenceKey();
            });
        }
        const requestedFilter = params.get('filter');
        if ([...document.querySelectorAll('[data-parking-filter]')].some(button => button.dataset.parkingFilter === requestedFilter)) {
            visitorFilter = requestedFilter;
            document.querySelectorAll('[data-parking-filter]').forEach(item => {
                item.setAttribute('aria-pressed', String(item.dataset.parkingFilter === visitorFilter));
            });
        }

        document.querySelectorAll('[data-parking-filter]').forEach(button => {
            button.addEventListener('click', () => {
                visitorFilter = button.dataset.parkingFilter;
                visitorListSize = 5;
                const url = new URL(location.href);
                if (visitorFilter === 'all') url.searchParams.delete('filter');
                else url.searchParams.set('filter', visitorFilter);
                history.replaceState(null, '', url);
                document.querySelectorAll('[data-parking-filter]').forEach(item => {
                    item.setAttribute('aria-pressed', String(item === button));
                });
                if (destination) {
                    clearStreetSelection();
                } else {
                    clearSearch({ resetView: false });
                }
                if (isMobile()) setPanelExpanded(true);
                renderVisitorChoices();
                updateEvidenceRendering();
            });
        });

        document.getElementById('more-parking').addEventListener('click', () => {
            visitorListSize += 10;
            renderVisitorChoices();
        });

        const requested = params.get('destination')?.trim();
        const reqLat = Number(params.get('lat'));
        const reqLng = Number(params.get('lng'));
        const reqCity = params.get('city')?.trim();
        if (
            requested &&
            reqCity &&
            Number.isFinite(reqLat) &&
            Number.isFinite(reqLng) &&
            reqLat > 42.22 && reqLat < 42.5 &&
            reqLng > -71.25 && reqLng < -70.95
        ) {
            focusDestination({ name: requested, city: reqCity, address: '', point: [reqLat, reqLng], kind: 'Destination' });
        } else if (requested && requested.length <= document.getElementById('search-input').maxLength) {
            document.getElementById('search-input').value = requested;
            document.getElementById('clear-search-btn').hidden = false;
            void searchForDestination(requested);
        }

        try {
            visitorChoices = (await fetchJson('/api/visitor-parking')).map((option, optionId) => ({ ...option, optionId }));
            visitorLoaded = true;
            renderVisitorChoices();
            const panel = document.getElementById('app-panel');
            map.on('moveend', () => {
                if (!panel.classList.contains('sheet-dragging')) renderVisitorChoices();
            });
            // Update at time boundaries without replacing the focused result every minute.
            function eligibleFlags() {
                const local = arrivalClock();
                return `${local.day}:${local.holiday || ''}:` + visitorChoices.map(o =>
                    visitorEligible(o, local) ? (noMeterFee(o, local) ? '2' : '1') : '0'
                ).join('');
            }
            let lastEligible = eligibleFlags();
            function refreshHours() {
                const next = eligibleFlags();
                if (next !== lastEligible) {
                    lastEligible = next;
                    updateArrivalLabel();
                    refreshSelectionStyles();
                    renderVisitorChoices();
                    refreshTimedDetail?.();
                }
            }
            window.setInterval(refreshHours, 30000);
            document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshHours(); });
        } catch (error) {
            document.getElementById('parking-list-status').textContent = 'Visitor parking could not be loaded. Reload to retry.';
        }
    });
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        minutesUntilWindowStart,
        shortTime,
        formatDuration,
        isHolidayWaived,
        noSundayMeterFee,
        noMeterFee,
        visitorEligible,
        visitorMatches,
        stayWarnings,
        mapRule,
        sundayNote
    };
}
