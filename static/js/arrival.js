// Parking rules use the civil date and time at the destination, including when the device is elsewhere.
const cityClock = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    year: 'numeric', month: '2-digit', day: '2-digit', weekday: 'short',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
});
let selectedArrival = null;
let selectedStayMinutes = 120;
let currentMinute = -1;
let currentClock = null;

function _utcWeekday(year, month, day) {
    return new Date(Date.UTC(year, month - 1, day)).getUTCDay();
}

function massachusettsHoliday(year, month, day) {
    // Fixed-date Massachusetts holidays. Under MA law, a Sunday holiday is observed on Monday.
    const fixed = [
        [1, 1, "New Year's Day"],
        [6, 19, 'Juneteenth'],
        [7, 4, 'Independence Day'],
        [11, 11, 'Veterans Day'],
        [12, 25, 'Christmas Day']
    ];
    for (const [m, d, label] of fixed) {
        if (month === m && day === d) return label;
        if (_utcWeekday(year, m, d) === 0) {
            const observed = new Date(Date.UTC(year, m - 1, d + 1));
            if (observed.getUTCMonth() + 1 === month && observed.getUTCDate() === day) {
                return `${label} (observed)`;
            }
        }
    }
    const weekday = _utcWeekday(year, month, day);
    const nth = Math.ceil(day / 7);
    if (month === 1 && weekday === 1 && nth === 3) return 'Martin Luther King, Jr. Day';
    if (month === 2 && weekday === 1 && nth === 3) return "Presidents' Day";
    if (month === 4 && weekday === 1 && nth === 3) return "Patriots' Day";
    if (month === 5 && weekday === 1 && day > 24) return 'Memorial Day';
    if (month === 9 && weekday === 1 && nth === 1) return 'Labor Day';
    if (month === 10 && weekday === 1 && nth === 2) return "Indigenous Peoples' Day";
    if (month === 11 && weekday === 4 && nth === 4) return 'Thanksgiving Day';
    return null;
}

function somervilleExtraHoliday(year, month, day) {
    // Somerville's official free-meter holiday list also includes the Friday after Thanksgiving.
    const weekday = _utcWeekday(year, month, day);
    if (month === 11 && weekday === 5 && day >= 23 && day <= 29) {
        return 'Day after Thanksgiving';
    }
    return null;
}

function localParkingTime(date) {
    const p = Object.fromEntries(cityClock.formatToParts(date).map(part => [part.type, part.value]));
    const year = Number(p.year);
    const month = Number(p.month);
    const dayOfMonth = Number(p.day);
    const holiday = massachusettsHoliday(year, month, dayOfMonth);
    return {
        date,
        value: `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`,
        year,
        month,
        dayOfMonth,
        minute: Number(p.hour) * 60 + Number(p.minute),
        day: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].indexOf(p.weekday),
        week: Math.ceil(dayOfMonth / 7),
        holiday,
        somervilleHoliday: holiday || somervilleExtraHoliday(year, month, dayOfMonth)
    };
}

function arrivalClock() {
    if (selectedArrival) return selectedArrival;
    const minute = Math.floor(Date.now() / 60000);
    if (minute !== currentMinute) {
        currentClock = localParkingTime(new Date());
        currentMinute = minute;
    }
    return currentClock;
}

function stayMinutes() {
    return selectedStayMinutes;
}

function parseArrival(value) {
    if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(value || '')) return null;
    // Boston uses these two UTC offsets. Round-trip to reject nonexistent spring-forward times.
    for (const offset of ['-05:00', '-04:00']) {
        const date = new Date(value + offset);
        if (!Number.isFinite(date.getTime())) continue;
        const clock = localParkingTime(date);
        if (clock.value === value) return clock;
    }
    return null;
}

function updateArrivalLabel() {
    const label = document.getElementById('arrival-label');
    if (label) {
        label.textContent = selectedArrival ? new Intl.DateTimeFormat('en-US', {
            timeZone: 'America/New_York',
            weekday: 'short', month: 'short', day: 'numeric', year: 'numeric',
            hour: 'numeric', minute: '2-digit'
        }).format(selectedArrival.date) : 'Now';
    }
    const pill = document.getElementById('arrival-holiday');
    if (pill) {
        const clock = arrivalClock();
        const holidayName = clock.holiday || clock.somervilleHoliday;
        pill.hidden = !holidayName;
        pill.textContent = holidayName ? `Holiday · ${holidayName}` : '';
    }
}

if (typeof document !== 'undefined') {
    document.addEventListener('DOMContentLoaded', () => {
        const editor = document.getElementById('arrival-editor');
        const input = document.getElementById('arrival-time');
        const form = document.getElementById('arrival-form');
        const staySelect = document.getElementById('stay-select');
        const params = new URLSearchParams(location.search);
        selectedArrival = parseArrival(params.get('arrival'));
        const requestedStay = params.get('stay');
        if (staySelect && requestedStay !== null && [...staySelect.options].some(o => o.value === requestedStay)) {
            staySelect.value = requestedStay;
            selectedStayMinutes = Number(requestedStay);
        } else if (staySelect) {
            selectedStayMinutes = Number(staySelect.value) || 0;
        }
        updateArrivalLabel();

        let openedFromMap = false;
        editor.addEventListener('toggle', () => {
            if (!editor.open) {
                if (openedFromMap && isMobile()) setPanelExpanded(false);
                openedFromMap = false;
                return;
            }
            input.setCustomValidity('');
            input.value = arrivalClock().value;
            if (isMobile()) {
                openedFromMap = document.getElementById('app-panel').classList.contains('sheet-collapsed');
                setPanelExpanded(true);
            }
        });

        function apply(clock) {
            selectedArrival = clock;
            const url = new URL(location.href);
            if (clock) url.searchParams.set('arrival', clock.value);
            else url.searchParams.delete('arrival');
            history.replaceState(null, '', url);
            updateArrivalLabel();
            editor.open = false;
            refreshSelectionStyles();
            renderVisitorChoices();
            refreshTimedDetail?.();
            editor.querySelector('summary').focus({ preventScroll: true });
        }

        input.addEventListener('input', () => input.setCustomValidity(''));
        form.addEventListener('submit', event => {
            event.preventDefault();
            const clock = parseArrival(input.value);
            if (clock) apply(clock);
            else {
                input.setCustomValidity('Choose a date and time that exists in Boston.');
                input.reportValidity();
            }
        });
        document.getElementById('arrival-now').addEventListener('click', () => apply(null));

        staySelect?.addEventListener('change', () => {
            selectedStayMinutes = Number(staySelect.value) || 0;
            const url = new URL(location.href);
            if (selectedStayMinutes === 120) url.searchParams.delete('stay');
            else url.searchParams.set('stay', String(selectedStayMinutes));
            history.replaceState(null, '', url);
            renderVisitorChoices();
            refreshTimedDetail?.();
        });
    });
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        massachusettsHoliday,
        somervilleExtraHoliday,
        localParkingTime,
        parseArrival
    };
}
