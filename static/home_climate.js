/* Homepage "Warehouse humidity" panel: latest Hub 2 reading and an SVG humidity chart.
   Data: GET /api/climate?range=24h|7d|30d, or ?start=…&end=… for a zoomed-in window
   (recorded every 5 minutes by the web app).
   Zoom: drag across the chart to zoom into that time window, or scroll the mouse wheel over the chart to zoom
   in and out (30 minutes to 30 days); double-click or "Reset zoom" to go back.
   Scroll bar under the chart: moves the shown window left (older) and right (newer) inside the last 30 days. */
((root) => {
    const W = 900, H = 260, PAD = {l: 38, r: 10, t: 10, b: 26};
    const x0 = PAD.l, x1 = W - PAD.r, y0 = H - PAD.b, y1 = PAD.t;
    const yOf = value => y0 - (value / 100) * (y0 - y1);

    const status = (latest, okMin, okMax, staleSeconds = 900) => {
        if (!latest) return {cls: 'stale', text: 'No readings yet'};
        if (latest.age_seconds > staleSeconds) return {cls: 'stale', text: `No new reading for ${ago(latest.age_seconds)}`};
        if (latest.humidity < okMin) return {cls: 'bad', text: `Too dry: below ${okMin} %`};
        if (latest.humidity > okMax) return {cls: 'bad', text: `Too humid: above ${okMax} %`};
        return {cls: 'ok', text: 'Within OK range'};
    };
    const ago = seconds => seconds < 90 ? 'just now' : seconds < 5400 ? `${Math.round(seconds / 60)} min ago`
        : seconds < 172800 ? `${Math.round(seconds / 3600)} h ago` : `${Math.round(seconds / 86400)} days ago`;

    // Builds the chart as an SVG string (exported for tests).
    const SPANS = {'24h': 864e5, '7d': 6048e5, '30d': 2592e6};
    const MIN_ZOOM_MS = 30 * 60e3;
    // Line breaks where readings are missing for more than 3 expected intervals (same buckets as the server).
    const gapFor = spanMs => spanMs <= 36 * 3600e3 ? 15 * 60e3 : spanMs <= 10 * 864e5 ? 90 * 60e3 : 9 * 3600e3;
    const tickLabel = (t, spanMs, first = false) => {
        const d = new Date(t);
        if (spanMs <= 36 * 3600e3) {   // the first label also names the day, so a moved window is clear
            return first ? d.toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'})
                : d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
        }
        if (spanMs <= 4 * 864e5) return d.toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit'});
        return d.toLocaleDateString([], {month: 'short', day: 'numeric'});
    };

    // view: optional {start, end} in ms for a zoomed-in window.
    const chartSvg = (points, okMin, okMax, range, view = null) => {
        const parts = [];
        parts.push(`<rect class="band" x="${x0}" y="${yOf(okMax)}" width="${x1 - x0}" height="${yOf(okMin) - yOf(okMax)}"/>`);
        for (const v of [0, 20, 40, 60, 80, 100]) {
            parts.push(`<line class="grid${v === okMin || v === okMax ? ' limit' : ''}" x1="${x0}" x2="${x1}" y1="${yOf(v)}" y2="${yOf(v)}"/>`);
            parts.push(`<text class="axis" x="${x0 - 6}" y="${yOf(v) + 4}" text-anchor="end">${v}</text>`);
        }
        if (!points.length) {
            parts.push(`<text class="empty" x="${(x0 + x1) / 2}" y="${H / 2}" text-anchor="middle">No readings in this period yet</text>`);
            return {svg: parts.join(''), xs: []};
        }
        const times = points.map(p => Date.parse(p.t));
        let start, end, spanMs;
        if (view) {
            ({start, end} = view); spanMs = end - start;
        } else {
            spanMs = SPANS[range] || SPANS['24h'];
            end = Math.max(Date.now(), times[times.length - 1]); start = end - spanMs;
        }
        const xOf = t => x0 + ((t - start) / spanMs) * (x1 - x0);
        // Time labels: 6 evenly spaced ticks.
        for (let i = 0; i <= 5; i++) {
            const t = start + (spanMs * i) / 5;
            parts.push(`<text class="axis" x="${xOf(t)}" y="${H - 6}" text-anchor="${i === 0 ? 'start' : i === 5 ? 'end' : 'middle'}">${tickLabel(t, spanMs, i === 0)}</text>`);
        }
        // Expected spacing comes from the data itself (5-minute readings or 30-minute / 3-hour averages),
        // so a zoomed-in view of averaged data still draws a line while finer data loads.
        const steps = times.slice(1).map((t, i) => t - times[i]).sort((a, b) => a - b);
        const typical = steps.length ? steps[Math.floor(steps.length / 2)] : 0;
        const gap = Math.max(gapFor(spanMs), typical * 3);
        parts.push(`<clipPath id="climate-clip"><rect x="${x0}" y="0" width="${x1 - x0}" height="${H}"/></clipPath>`);
        let d = '';
        points.forEach((p, i) => {
            const cmd = i === 0 || times[i] - times[i - 1] > gap ? 'M' : 'L';
            d += `${cmd}${xOf(times[i]).toFixed(1)},${yOf(p.humidity).toFixed(1)}`;
        });
        parts.push(`<path class="line" clip-path="url(#climate-clip)" d="${d}"/>`);
        points.forEach((p, i) => {
            if ((p.humidity < okMin || p.humidity > okMax) && times[i] >= start && times[i] <= end) {
                parts.push(`<circle class="out" cx="${xOf(times[i]).toFixed(1)}" cy="${yOf(p.humidity).toFixed(1)}" r="2.5"/>`);
            }
        });
        parts.push(`<line class="cursor" x1="0" x2="0" y1="${y1}" y2="${y0}" visibility="hidden"/>`);
        const inView = times.map((t, i) => (t >= start && t <= end ? i : -1)).filter(i => i >= 0);
        return {svg: parts.join(''), xs: times.map(xOf), start, end, inView};
    };

    // Turns a drag between two chart x positions into a time window (null if too small to be a zoom).
    const zoomWindow = (fromX, toX, start, end, now = Date.now()) => {
        const a = Math.max(x0, Math.min(fromX, toX)), b = Math.min(x1, Math.max(fromX, toX));
        if (b - a < 8) return null;
        const tOf = x => start + ((x - x0) / (x1 - x0)) * (end - start);
        let zs = tOf(a), ze = Math.min(tOf(b), now);
        if (ze - zs < MIN_ZOOM_MS) {
            const mid = (zs + ze) / 2;
            zs = mid - MIN_ZOOM_MS / 2; ze = Math.min(now, zs + MIN_ZOOM_MS); zs = ze - MIN_ZOOM_MS;
        }
        return {start: Math.max(zs, now - SPANS['30d']), end: ze};
    };

    const MAX_MS = SPANS['30d'];
    // Keeps a window inside the last 30 days, between 30 minutes and 30 days long.
    const clampWindow = (start, end, now = Date.now()) => {
        const span = Math.min(MAX_MS, Math.max(MIN_ZOOM_MS, end - start));
        if (end > now) { end = now; start = end - span; }
        if (start < now - MAX_MS) { start = now - MAX_MS; end = start + span; }
        return {start, end: Math.min(end, now)};
    };
    // Mouse wheel: factor > 1 zooms out, < 1 zooms in; the time under the cursor stays in place.
    const wheelWindow = (start, end, anchor, factor, now = Date.now()) => {
        const span = Math.min(MAX_MS, Math.max(MIN_ZOOM_MS, (end - start) * factor)), share = (anchor - start) / (end - start);
        return clampWindow(anchor - share * span, anchor - share * span + span, now);
    };
    // Scroll bar: moves the window by deltaMs (negative = older) without changing its length.
    const panWindow = (start, end, deltaMs, now = Date.now()) => clampWindow(start + deltaMs, end + deltaMs, now);
    // Scroll bar thumb position and width, as % of the 30-day track.
    const scrollThumb = (start, end, now = Date.now()) => {
        const origin = now - MAX_MS;
        return {left: Math.max(0, ((start - origin) / MAX_MS) * 100), width: Math.min(100, ((end - start) / MAX_MS) * 100)};
    };

    // Humidifier power, weekend mode and manual hold, from GET /api/humidifier (exported for tests).
    // End of a manual pause: the time, plus "tomorrow" or the date if it is not today.
    const clock = (iso, now = new Date()) => {
        const at = new Date(iso), time = at.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
        const day = d => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
        const days = Math.round((day(at) - day(now)) / 864e5);
        if (days === 0) return time;
        if (days === 1) return `${time} tomorrow`;
        return `${at.toLocaleDateString([], {weekday: 'short', month: 'short', day: 'numeric'})} ${time}`;
    };
    const controlView = data => {
        const control = (data && data.control) || null;
        const power = data && (data.power === 'on' || data.power === 'off') ? data.power : 'unknown';
        const view = {
            enabled: Boolean(control && control.enabled),
            power: {text: data && data.power ? (power === 'unknown' ? 'Unknown' : power.toUpperCase()) : 'Unavailable',
                    cls: power, title: power === 'on' && data.mode_name ? `${data.mode_name} mode` : '',
                    button: power === 'on' ? 'Turn off' : power === 'off' ? 'Turn on' : null,
                    next: power === 'on' ? 'off' : 'on'},
            weekend: {text: '--', cls: 'unknown', title: '', button: null, next: true},
            hold: {text: '--', resume: false},
        };
        if (!control) return view;
        const days = control.backup_days.join(', ');
        view.weekend = {text: control.weekend_mode ? 'ON' : 'OFF', cls: control.weekend_mode ? 'on' : 'off',
                        title: `${days}: the SwitchBot stays off and turns on below ${control.on_below} % (off again at ${control.off_at} %).`,
                        button: control.weekend_mode ? 'Turn off' : 'Turn on', next: !control.weekend_mode};
        view.hold = control.hold
            ? {text: `Manual ${control.hold.action.toUpperCase()} until ${clock(control.hold.until)}`, resume: true}
            : {text: 'Automatic', resume: false};
        return view;
    };
    const confirmText = (kind, value, control) => {
        if (kind === 'auto') return 'Resume automatic control now?';
        if (kind === 'weekend') {
            return value
                ? `Turn weekend mode ON? On ${control.backup_days.join(', ')} the SwitchBot stays off and turns on only below ${control.on_below} %.`
                : 'Turn weekend mode OFF? The SwitchBot then stays on every day.';
        }
        const pause = `Automatic control pauses for ${control.hold_minutes} minutes`;
        return value === 'off'
            ? `Turn the humidifier OFF? ${pause}, or less if the room drops below ${control.on_below} %.`
            : `Turn the humidifier ON in Target humidity mode? ${pause}.`;
    };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = {status, chartSvg, ago, zoomWindow, clampWindow, wheelWindow, panWindow, scrollThumb,
                          controlView, confirmText, clock};
    }
    if (typeof document === 'undefined') return;
    const panel = document.getElementById('climate-panel');
    if (!panel) return;
    const okMin = Number(panel.dataset.okMin), okMax = Number(panel.dataset.okMax);
    const $ = id => document.getElementById(id);
    const svg = $('climate-svg'), tip = $('climate-tip');
    let range = '24h', view = null, lastData = null, current = {points: [], xs: [], start: 0, end: 0};
    const resetButton = $('climate-zoom-reset'), track = $('climate-scroll'), thumb = $('climate-scroll-thumb');
    const shown = () => view || {start: Date.now() - SPANS[range], end: Date.now()};
    const pressRange = () => {
        for (const button of panel.querySelectorAll('[data-range]')) {
            button.setAttribute('aria-pressed', String(!view && button.dataset.range === range));
        }
        if (resetButton) resetButton.hidden = !view;
        if (thumb) {
            const {start, end} = shown(), pos = scrollThumb(start, end);
            thumb.style.left = `${pos.left}%`; thumb.style.width = `${pos.width}%`;
            const fmt = t => new Date(t).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
            thumb.setAttribute('aria-valuenow', String(Math.round(pos.left)));
            thumb.setAttribute('aria-valuetext', `${fmt(start)} to ${fmt(end)}`);
            track.classList.toggle('full', pos.width >= 99.5);
        }
    };

    const render = data => {
        const latest = data.latest, state = status(latest, okMin, okMax);
        $('climate-humidity').textContent = latest ? latest.humidity : '--';
        $('climate-temp').textContent = latest && latest.temperature != null ? `${latest.temperature.toFixed(1)} °C` : '--';
        $('climate-updated').textContent = latest ? ago(latest.age_seconds) : '--';
        $('climate-updated').title = latest ? new Date(latest.t).toLocaleString() : '';
        if (latest && latest.device) $('climate-source').textContent = `SwitchBot ${latest.device}`;
        const box = $('climate-status');
        box.textContent = state.text; box.className = `climate-status ${state.cls}`;
        panel.dataset.state = state.cls;
        lastData = data;
        const chart = chartSvg(data.points, okMin, okMax, data.range, view);
        svg.innerHTML = chart.svg;
        current = {points: chart.inView.map(i => data.points[i]), xs: chart.inView.map(i => chart.xs[i]), start: chart.start, end: chart.end};
        const values = data.points.map(p => p.humidity);
        const period = view ? `${new Date(view.start).toLocaleString()} to ${new Date(view.end).toLocaleString()}` : `the last ${data.range}`;
        $('climate-caption').textContent = values.length
            ? `Humidity over ${period}: ${Math.min(...values)}–${Math.max(...values)} % RH; OK range ${okMin}–${okMax} %.`
            : 'No humidity readings in this period yet.';
    };
    // Humidifier power, weekend mode and manual hold. The server asks SwitchBot at most once a minute.
    // Every change needs the control password (HUMIDIFIER_CONTROL_PASSWORD); the buttons exist only if it is set.
    let humidifierData = null, pending = null;
    const showHumidifier = data => {
        humidifierData = data;
        const view = controlView(data);
        const label = $('climate-hum-power'), weekend = $('climate-weekend'), hold = $('climate-hum-hold');
        label.textContent = view.power.text; label.className = `hum-state ${view.power.cls}`; label.title = view.power.title;
        weekend.textContent = view.weekend.text; weekend.className = `hum-state ${view.weekend.cls}`; weekend.title = view.weekend.title;
        hold.textContent = view.hold.text;
        const buttons = {'hum-power-btn': view.power.button, 'hum-weekend-btn': view.weekend.button,
                         'hum-auto-btn': view.hold.resume ? 'Resume automatic' : null};
        for (const [id, text] of Object.entries(buttons)) {
            const button = $(id);
            if (!button) continue;
            button.hidden = !view.enabled || !text;
            if (text) button.textContent = text;
        }
    };
    const loadHumidifier = async (fresh = false) => {
        if (!$('climate-hum-power')) return;
        let data = null;
        try {
            const response = await fetch(`/api/humidifier${fresh ? '?refresh=1' : ''}`, {cache: 'no-store'});
            data = await response.json();
            if (!response.ok) data = {control: data.control};  // status failed; control settings may still be there
        } catch (_) { data = null; }
        showHumidifier(data);
    };
    const form = $('hum-confirm');
    if (form) {
        const password = $('hum-password'), errorBox = $('hum-confirm-error'), ok = $('hum-confirm-ok');
        const close = () => { form.hidden = true; password.value = ''; errorBox.textContent = ''; pending = null; };
        for (const button of panel.querySelectorAll('[data-hum-action]')) {
            button.addEventListener('click', () => {
                const view = controlView(humidifierData), control = humidifierData && humidifierData.control;
                if (!control) return;
                const kind = button.dataset.humAction;
                const value = kind === 'power' ? view.power.next : kind === 'weekend' ? view.weekend.next : null;
                pending = {kind, value};
                $('hum-confirm-text').textContent = confirmText(kind, value, control);
                errorBox.textContent = ''; form.hidden = false; password.focus();
            });
        }
        $('hum-confirm-cancel').addEventListener('click', close);
        form.addEventListener('submit', async event => {
            event.preventDefault();
            if (!pending) return;
            const {kind, value} = pending;
            const url = kind === 'weekend' ? '/api/humidifier/weekend-mode' : '/api/humidifier/power';
            const body = kind === 'weekend' ? {enabled: value} : {action: kind === 'auto' ? 'auto' : value};
            ok.disabled = true; ok.textContent = 'Sending…';
            try {
                const response = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
                                                   body: JSON.stringify({...body, password: password.value})});
                const reply = await response.json().catch(() => ({}));
                if (!response.ok) { errorBox.textContent = reply.error || 'The command failed.'; password.select(); return; }
                close();
                await loadHumidifier(true);
            } catch (_) {
                errorBox.textContent = 'No connection to the server.';
            } finally { ok.disabled = false; ok.textContent = 'Confirm'; }
        });
    }
    let loadSeq = 0;
    const load = async (fresh = false) => {
        const humidifier = loadHumidifier(fresh), seq = ++loadSeq;
        try {
            const query = view ? `start=${new Date(view.start).toISOString()}&end=${new Date(view.end).toISOString()}` : `range=${range}`;
            const response = await fetch(`/api/climate?${query}${fresh ? '&refresh=1' : ''}`, {cache: 'no-store'});
            if (!response.ok) throw Error();
            const data = await response.json();
            if (seq === loadSeq) render(data);  // ignore an older reply that arrives after a newer one
        } catch (_) {
            const box = $('climate-status');
            box.textContent = 'Humidity data is unavailable right now.'; box.className = 'climate-status stale';
        }
        await humidifier;
    };
    // Refresh: fresh Hub 2 reading + humidifier status (the server allows one fresh reading per minute).
    const refreshButton = $('climate-refresh');
    refreshButton.addEventListener('click', async () => {
        refreshButton.disabled = true; refreshButton.textContent = 'Refreshing…';
        try { await load(true); } finally { refreshButton.disabled = false; refreshButton.textContent = 'Refresh'; }
    });
    for (const button of panel.querySelectorAll('[data-range]')) {
        button.addEventListener('click', () => {
            range = button.dataset.range; view = null;
            pressRange(); load();
        });
    }
    // Zoom: drag across the chart to zoom into that window; double-click or Reset to go back.
    const svgX = event => { const rect = svg.getBoundingClientRect(); return ((event.clientX - rect.left) / rect.width) * W; };
    let dragFrom = null;
    const selection = () => {
        let box = svg.querySelector('.zoom-box');
        if (!box) {
            box = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
            box.setAttribute('class', 'zoom-box'); box.setAttribute('y', y1); box.setAttribute('height', y0 - y1);
            svg.appendChild(box);
        }
        return box;
    };
    // A window that ends now and matches 24 h / 7 d / 30 d is shown as that tab.
    let fetchTimer = null;
    const zoomTo = (next, {quick = false} = {}) => {
        if (next && Date.now() - next.end < 120e3) {
            const preset = Object.keys(SPANS).find(key => Math.abs(next.end - next.start - SPANS[key]) < SPANS[key] * 0.02);
            if (preset) { range = preset; next = null; }
        }
        view = next; pressRange();
        if (quick && lastData) {               // redraw at once with the data we have; fetch at most every 250 ms
            render(lastData);
            fetchTimer ??= setTimeout(() => { fetchTimer = null; load(); }, 250);
        } else { clearTimeout(fetchTimer); fetchTimer = null; load(); }
    };
    const resetZoom = () => { if (view) zoomTo(null); };
    resetButton?.addEventListener('click', resetZoom);  // optional: double-click also resets
    svg.addEventListener('dblclick', resetZoom);
    // Scroll bar: drag the thumb, click the track to jump there, or use the arrow keys on the thumb.
    const panBy = deltaMs => { const {start, end} = shown(); zoomTo(panWindow(start, end, deltaMs), {quick: true}); };
    if (track && thumb) {
        let grab = null;
        thumb.addEventListener('pointerdown', event => {
            if (event.button !== 0) return;
            event.preventDefault(); event.stopPropagation();
            grab = {x: event.clientX, window: shown()};
            thumb.setPointerCapture(event.pointerId); thumb.classList.add('dragging');
        });
        thumb.addEventListener('pointermove', event => {
            if (!grab) return;
            const deltaMs = ((event.clientX - grab.x) / track.clientWidth) * MAX_MS;
            zoomTo(panWindow(grab.window.start, grab.window.end, deltaMs), {quick: true});
        });
        const release = () => { grab = null; thumb.classList.remove('dragging'); };
        thumb.addEventListener('pointerup', release);
        thumb.addEventListener('pointercancel', release);
        track.addEventListener('pointerdown', event => {
            if (event.target !== track || event.button !== 0) return;
            const rect = track.getBoundingClientRect(), {start, end} = shown();
            const center = Date.now() - MAX_MS + ((event.clientX - rect.left) / rect.width) * MAX_MS;
            zoomTo(panWindow(start, end, center - (start + end) / 2));
        });
        thumb.addEventListener('keydown', event => {
            const {start, end} = shown(), step = (end - start) / 4;
            const delta = {ArrowLeft: -step, ArrowRight: step, PageUp: -(end - start), PageDown: end - start,
                           Home: -MAX_MS, End: MAX_MS}[event.key];
            if (delta === undefined) return;
            event.preventDefault(); panBy(delta);
        });
    }
    // Mouse wheel over the chart: zoom in and out around the time under the cursor.
    // Sideways scrolling (trackpad, or Shift + wheel) moves the chart like the scroll bar.
    svg.addEventListener('wheel', event => {
        if (!current.end) return;
        event.preventDefault();
        const sideways = event.shiftKey ? event.deltaY || event.deltaX : Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : 0;
        if (sideways) {
            panBy((sideways / Math.max(1, svg.clientWidth)) * (current.end - current.start));
            return;
        }
        const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1);
        const x = Math.min(x1, Math.max(x0, svgX(event)));
        const anchor = current.start + ((x - x0) / (x1 - x0)) * (current.end - current.start);
        zoomTo(wheelWindow(current.start, current.end, anchor, Math.exp(Math.max(-300, Math.min(300, delta)) * 0.0015)), {quick: true});
    }, {passive: false});
    svg.addEventListener('pointerdown', event => {
        if (event.button !== 0 || !current.end) return;
        dragFrom = svgX(event);
        svg.setPointerCapture(event.pointerId);
    });
    svg.addEventListener('pointerup', event => {
        if (dragFrom === null) return;
        const next = zoomWindow(dragFrom, svgX(event), current.start, current.end);
        dragFrom = null;
        svg.querySelector('.zoom-box')?.remove();
        if (next) zoomTo(next);
    });
    svg.addEventListener('pointercancel', () => { dragFrom = null; svg.querySelector('.zoom-box')?.remove(); });
    // Hover: nearest reading.
    svg.addEventListener('pointermove', event => {
        const x = svgX(event), rect = svg.getBoundingClientRect();
        if (dragFrom !== null) {
            const box = selection(), a = Math.max(x0, Math.min(dragFrom, x)), b = Math.min(x1, Math.max(dragFrom, x));
            box.setAttribute('x', a); box.setAttribute('width', Math.max(0, b - a));
        }
        if (!current.xs.length) return;
        let best = 0;
        current.xs.forEach((value, i) => { if (Math.abs(value - x) < Math.abs(current.xs[best] - x)) best = i; });
        const point = current.points[best], cursor = svg.querySelector('.cursor');
        cursor.setAttribute('x1', current.xs[best]); cursor.setAttribute('x2', current.xs[best]); cursor.setAttribute('visibility', 'visible');
        tip.hidden = false;
        tip.textContent = `${point.humidity} % RH${point.temperature != null ? ` · ${point.temperature} °C` : ''} · ${new Date(point.t).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'})}`;
        tip.style.left = `${Math.min(rect.width - 10, Math.max(10, (current.xs[best] / W) * rect.width))}px`;
    });
    svg.addEventListener('pointerleave', () => { tip.hidden = true; svg.querySelector('.cursor')?.setAttribute('visibility', 'hidden'); });
    pressRange();
    load();
    setInterval(load, 60000);
})(globalThis);
