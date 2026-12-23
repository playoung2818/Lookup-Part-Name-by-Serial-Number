const assert = require('node:assert/strict');
const {status, chartSvg, ago, zoomWindow, clampWindow, wheelWindow, panWindow, scrollThumb} = require('../static/home_climate.js');

// OK range is inclusive: 40 and 80 are fine, 39 and 81 are not.
assert.equal(status({humidity: 40, age_seconds: 60}, 40, 80).cls, 'ok');
assert.equal(status({humidity: 80, age_seconds: 60}, 40, 80).cls, 'ok');
assert.match(status({humidity: 39, age_seconds: 60}, 40, 80).text, /Too dry/);
assert.match(status({humidity: 81, age_seconds: 60}, 40, 80).text, /Too humid/);
assert.equal(status({humidity: 50, age_seconds: 3600}, 40, 80).cls, 'stale');
assert.equal(status(null, 40, 80).text, 'No readings yet');
assert.equal(ago(30), 'just now');
assert.equal(ago(600), '10 min ago');

const now = Date.now();
const points = [0, 5, 10, 60].map((min, i) => ({t: new Date(now - (60 - min) * 60e3).toISOString(), humidity: [50, 85, 60, 55][i], temperature: 21}));
const chart = chartSvg(points, 40, 80, '24h');
assert.equal(chart.xs.length, 4);
assert.equal((chart.svg.match(/class="out"/g) || []).length, 1, 'only the 85 % reading is flagged');
assert.match(chart.svg, /class="band"/);
assert.equal((chart.svg.match(/[ML]\d/g) || []).filter(s => s[0] === 'M').length, 2, 'line breaks at the 50-minute gap');
assert.match(chartSvg([], 40, 80, '7d').svg, /No readings in this period yet/);

// Zoom: a drag over the middle half of the chart picks the middle half of the period.
const start = now - 864e5, end = now;
const zoom = zoomWindow(38 + 852 / 4, 38 + 852 * 3 / 4, start, end, now);
assert.ok(Math.abs(zoom.start - (start + 864e5 / 4)) < 1 && Math.abs(zoom.end - (start + 864e5 * 3 / 4)) < 1);
assert.equal(zoomWindow(100, 104, start, end, now), null, 'a click is not a zoom');
const tiny = zoomWindow(400, 410, now - 36e5, now, now);
assert.equal(tiny.end - tiny.start, 30 * 60e3, 'zoom is at least 30 minutes');
const zoomed = chartSvg(points, 40, 80, '30d', {start: now - 2 * 36e5, end: now});
assert.ok(Math.abs(zoomed.xs[3] - 890) < 1, 'zoomed chart places the newest reading at the right edge');
assert.equal(zoomed.start, now - 2 * 36e5);

// Scroll bar: moving keeps the window length and stops at now and at 30 days ago.
const p1 = panWindow(now - 864e5, now, -2 * 864e5, now);
assert.deepEqual([p1.start, p1.end], [now - 3 * 864e5, now - 2 * 864e5]);
assert.equal(panWindow(now - 864e5, now, 864e5, now).end, now, 'cannot move into the future');
assert.equal(panWindow(now - 864e5, now, -99 * 864e5, now).start, now - 2592e6, 'cannot move past 30 days');
const thumb = scrollThumb(now - 864e5, now, now);
assert.ok(Math.abs(thumb.width - 100 / 30) < 1e-9 && Math.abs(thumb.left + thumb.width - 100) < 1e-9, '24 h = last 1/30 of the bar');
assert.equal(scrollThumb(now - 2592e6, now, now).width, 100);
// Windows stay inside the last 30 days and never end in the future.
const c = clampWindow(now - 36e5, now + 36e5, now);
assert.equal(c.end, now); assert.equal(c.end - c.start, 2 * 36e5);
assert.equal(clampWindow(now - 40 * 864e5, now - 39 * 864e5, now).start, now - 2592e6);
// Wheel: zooming in keeps the time under the cursor in the same place.
const w = wheelWindow(now - 864e5, now, now - 864e5 / 2, 0.5, now);
assert.equal(w.end - w.start, 864e5 / 2); assert.equal(w.start, now - 864e5 * 3 / 4);
assert.equal(wheelWindow(now - 864e5, now, now, 1e6, now).end - wheelWindow(now - 864e5, now, now, 1e6, now).start, 2592e6, 'zoom out stops at 30 days');

// Zoomed into 3-hour averages (e.g. from the 30 d view): the line must still be drawn, not broken at every point.
const avg = Array.from({length: 40}, (_, i) => ({t: new Date(now - (39 - i) * 3 * 36e5).toISOString(), humidity: 50, temperature: 21}));
const zoomedAvg = chartSvg(avg, 40, 80, '30d', {start: now - 12 * 36e5, end: now});
assert.ok((zoomedAvg.svg.match(/L-?\d/g) || []).length >= 30, 'averaged data still draws a connected line');
assert.match(zoomedAvg.svg, /clip-path="url\(#climate-clip\)"/, 'line is kept inside the plot area');
assert.deepEqual(zoomedAvg.inView, [35, 36, 37, 38, 39], 'hover only uses readings inside the window');
console.log('Homepage humidity status, inclusive range, staleness, chart and zoom tests passed.');

// Humidifier controls: buttons, weekend mode and manual hold.
const {controlView, confirmText} = require('../static/home_climate.js');
const control = {enabled: true, weekend_mode: true, backup_days: ['Sat', 'Sun'], on_below: 42, off_at: 45, hold_minutes: 60, hold: null};
let v = controlView({power: 'on', mode_name: 'Target humidity', control});
assert.deepEqual([v.power.text, v.power.button, v.power.next, v.weekend.text, v.weekend.button, v.weekend.next, v.hold.text, v.hold.resume],
                 ['ON', 'Turn off', 'off', 'ON', 'Turn off', false, 'Automatic', false]);
v = controlView({power: 'off', control: {...control, weekend_mode: false, hold: {action: 'off', until: new Date().toISOString()}}});
assert.deepEqual([v.power.button, v.power.next, v.weekend.text, v.weekend.next, v.hold.resume], ['Turn on', 'on', 'OFF', true, true]);
assert.match(v.hold.text, /^Manual OFF until /);
v = controlView(null);
assert.deepEqual([v.enabled, v.power.text, v.power.button, v.weekend.button], [false, 'Unavailable', null, null]);
v = controlView({control: {...control, enabled: false}});            // status failed, settings still shown
assert.deepEqual([v.enabled, v.power.button, v.weekend.text], [false, null, 'ON']);
assert.match(confirmText('power', 'off', control), /OFF\? Automatic control pauses for 60 minutes, or less if the room drops below 42 %/);
assert.match(confirmText('power', 'on', control), /Target humidity mode/);
assert.match(confirmText('weekend', true, control), /On Sat, Sun the SwitchBot stays off and turns on only below 42 %/);
assert.match(confirmText('weekend', false, control), /stays on every day/);
assert.equal(confirmText('auto', null, control), 'Resume automatic control now?');
console.log('Humidifier control view tests passed.');

// Pause end: plain time today, "tomorrow" after midnight, else the date.
const {clock} = require('../static/home_climate.js');
const base = new Date(2026, 11, 23, 16, 30);
assert.doesNotMatch(clock(new Date(2026, 11, 23, 17, 30).toISOString(), base), /tomorrow|Dec/);
assert.match(clock(new Date(2026, 11, 24, 0, 30).toISOString(), base), / tomorrow$/);
assert.match(clock(new Date(2026, 11, 25, 9, 0).toISOString(), base), /Dec/);
console.log('Pause end label tests passed.');
