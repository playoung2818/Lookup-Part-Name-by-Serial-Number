// Outgoing Form Map: edit, re-check and push new outgoing rows (templates/outgoing_map.html).
(function () {
  'use strict';
  const dataNode = document.getElementById('om-data');
  if (!dataNode) return;
  const config = JSON.parse(dataNode.textContent);
  const FIELDS = [['outgoing', 'Outgoing Form#'], ['so', 'WO/SO #'], ['customer', 'Customer'], ['invoice', 'Invoice#'], ['date', 'Invoice Date']];
  const rows = config.rows.map((row) => Object.assign({}, row, { selected: false, edited: false, pushed: false }));
  const body = document.getElementById('om-rows');
  const statusBox = document.getElementById('om-status');
  const pushButton = document.getElementById('om-push');
  const filterText = document.getElementById('om-filter-text');
  const filterStatus = document.getElementById('om-filter-status');
  const elements = new Map(); // row id -> {tr, checkbox, status, issues, inputs}
  let busy = false;

  const key = (value) => String(value || '').replace(/\s+/g, ' ').trim().toUpperCase();
  const active = () => rows.filter((row) => !row.pushed);
  const shownStatus = (row) => (row.pushed ? 'pushed' : row.edited ? 'edited' : row.status);

  // Select outgoing numbers whose rows are all ready (a number is pushed with all its rows).
  function selectReady() {
    const blocked = new Set(active().filter((row) => row.status !== 'ready' || row.edited).map((row) => key(row.outgoing)));
    active().forEach((row) => { if (!blocked.has(key(row.outgoing))) row.selected = true; });
  }

  function cell(tr, child) {
    const td = document.createElement('td');
    if (child) td.append(child);
    tr.append(td);
    return td;
  }

  function buildRow(row) {
    const tr = document.createElement('tr');
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.className = 'form-check-input';
    checkbox.setAttribute('aria-label', 'Push ' + row.outgoing);
    checkbox.addEventListener('change', () => selectGroup(row.outgoing, checkbox.checked));
    cell(tr, checkbox);
    const status = document.createElement('span');
    cell(tr, status);
    const inputs = {};
    FIELDS.forEach(([name, label]) => {
      const input = document.createElement('input');
      input.className = 'form-control form-control-sm' + (name === 'outgoing' ? ' om-mono' : '');
      input.value = row[name] || '';
      input.maxLength = 255;
      input.setAttribute('aria-label', label + ' (file row ' + (row.source_row || '') + ')');
      if (name === 'date') input.placeholder = 'YYYY-MM-DD';
      input.addEventListener('input', () => {
        const oldKey = key(row.outgoing);
        row[name] = input.value;
        row.edited = true;
        if (name === 'outgoing' && key(row.outgoing) !== oldKey) row.selected = false;
        update(row);
        updateCount();
      });
      inputs[name] = input;
      cell(tr, input).className = 'om-cell-' + name;
    });
    const issues = document.createElement('ul');
    issues.className = 'om-issues';
    cell(tr, issues);
    cell(tr, document.createTextNode(row.source_rows ? row.source_rows.join(', ') : row.source_row || '')).className = 'om-muted';
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'btn btn-sm btn-outline-danger';
    remove.textContent = '✕';
    remove.title = 'Delete this row (not pushed)';
    remove.setAttribute('aria-label', 'Delete row ' + (row.source_row || ''));
    remove.addEventListener('click', () => {
      rows.splice(rows.indexOf(row), 1);
      elements.delete(row.id);
      tr.remove();
      updateCount();
    });
    cell(tr, remove);
    elements.set(row.id, { tr, checkbox, status, issues, inputs, remove });
    update(row);
    return tr;
  }

  function update(row) {
    const el = elements.get(row.id);
    if (!el) return;
    const state = shownStatus(row);
    el.status.className = 'om-badge om-' + state;
    el.status.textContent = state;
    el.checkbox.checked = row.selected && !row.pushed;
    el.checkbox.disabled = row.pushed;
    el.remove.disabled = row.pushed;
    Object.values(el.inputs).forEach((input) => { input.readOnly = row.pushed; });
    el.tr.className = 'om-row-' + state + (row.selected && !row.pushed ? ' om-row-selected' : '');
    el.issues.replaceChildren();
    (row.errors || []).forEach((text) => addIssue(el.issues, text, 'om-issue-error'));
    (row.warnings || []).forEach((text) => addIssue(el.issues, text, 'om-issue-warning'));
    if (row.edited) addIssue(el.issues, 'Edited — press Re-check', 'om-issue-edited');
    el.tr.hidden = !matchesFilter(row);
  }

  function addIssue(list, text, className) {
    const li = document.createElement('li');
    li.className = className;
    li.textContent = text;
    list.append(li);
  }

  function selectGroup(outgoing, selected) {
    const groupKey = key(outgoing);
    active().forEach((row) => {
      if (key(row.outgoing) === groupKey) {
        row.selected = selected;
        update(row);
      }
    });
    updateCount();
  }

  function matchesFilter(row) {
    const wanted = filterStatus.value;
    if (wanted === 'selected' ? !(row.selected && !row.pushed) : wanted && shownStatus(row) !== wanted) return false;
    const text = filterText.value.trim().toLowerCase();
    return !text || FIELDS.some(([name]) => String(row[name] || '').toLowerCase().includes(text));
  }

  function updateCount() {
    const selected = active().filter((row) => row.selected);
    const groups = new Set(selected.map((row) => key(row.outgoing)));
    pushButton.textContent = 'Push selected (' + groups.size + ' outgoing# / ' + selected.length + ' rows)';
    pushButton.disabled = busy || !selected.length;
  }

  function say(message, kind) {
    statusBox.textContent = message;
    statusBox.className = 'om-status' + (kind ? ' om-status-' + kind : '');
  }

  function applyResults(results) {
    const byId = new Map(results.map((row) => [row.id, row]));
    rows.forEach((row) => {
      const result = byId.get(row.id);
      if (!result) return;
      FIELDS.forEach(([name]) => { row[name] = result[name]; });
      row.errors = result.errors;
      row.warnings = result.warnings;
      row.status = result.status;
      row.edited = false;
      const el = elements.get(row.id);
      if (el) FIELDS.forEach(([name]) => { el.inputs[name].value = row[name] || ''; }); // show cleaned values
      update(row);
    });
    updateCount();
  }

  async function send(url, payloadRows) {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': config.csrf },
      body: JSON.stringify({ filename: config.filename, rows: payloadRows }),
    });
    let data = null;
    try { data = await response.json(); } catch (error) { /* HTML error page */ }
    if (!data) throw new Error('Request failed (' + response.status + '). Reload the page and try again.');
    return data;
  }

  const payload = () => active().map((row) => {
    const item = { id: row.id, source_row: row.source_row, selected: row.selected };
    FIELDS.forEach(([name]) => { item[name] = row[name]; });
    return item;
  });

  async function run(label, action) {
    if (busy) return;
    busy = true;
    document.querySelectorAll('.om-toolbar button').forEach((button) => { button.disabled = true; });
    say(label + '…');
    try {
      await action();
    } catch (error) {
      say(error.message, 'error');
    } finally {
      busy = false;
      document.querySelectorAll('.om-toolbar button').forEach((button) => { button.disabled = false; });
      updateCount();
    }
  }

  document.getElementById('om-check').addEventListener('click', () => run('Checking', async () => {
    if (!active().length) return say('No rows left to check.');
    const data = await send(config.check_url, payload());
    if (!data.ok) return say(data.message || 'Check failed.', 'error');
    applyResults(data.rows);
    const errors = active().filter((row) => row.status === 'error').length;
    say('Checked. ' + (errors ? errors + ' row(s) have errors.' : 'No errors.'), errors ? 'warning' : 'ok');
  }));

  pushButton.addEventListener('click', () => run('Pushing', async () => {
    const selected = active().filter((row) => row.selected);
    const groups = new Set(selected.map((row) => key(row.outgoing)));
    const edited = selected.filter((row) => row.edited).length;
    const question = 'Insert ' + selected.length + ' row(s) for ' + groups.size + ' outgoing number(s) into outgoing_records?' +
      (edited ? '\n\n' + edited + ' edited row(s) will be checked again first.' : '');
    if (!window.confirm(question)) return say('Push cancelled.');
    const data = await send(config.push_url, payload());
    if (data.rows) applyResults(data.rows);
    if (!data.ok) return say(data.message || 'Nothing was pushed.', 'error');
    const pushed = new Set(data.pushed_ids);
    rows.forEach((row) => {
      if (pushed.has(row.id)) {
        row.pushed = true;
        row.selected = false;
        update(row);
      }
    });
    say(data.message, 'ok');
  }));

  document.getElementById('om-select-ready').addEventListener('click', () => {
    selectReady();
    active().forEach(update);
    updateCount();
  });
  document.getElementById('om-select-none').addEventListener('click', () => {
    active().forEach((row) => { row.selected = false; update(row); });
    updateCount();
  });

  document.getElementById('om-download').addEventListener('click', () => {
    const quote = (value) => {
      let text = String(value == null ? '' : value);
      if (/^[=+\-@\t\r]/.test(text)) text = "'" + text; // keep Excel from running formulas
      return '"' + text.replace(/"/g, '""') + '"';
    };
    const lines = [['Status', ...FIELDS.map(([, label]) => label), 'Issues', 'File row']];
    rows.forEach((row) => lines.push([shownStatus(row), ...FIELDS.map(([name]) => row[name]),
      [...(row.errors || []), ...(row.warnings || [])].join('; '), row.source_row]));
    const blob = new Blob(['\ufeff' + lines.map((line) => line.map(quote).join(',')).join('\r\n')], { type: 'text/csv;charset=utf-8' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = 'outgoing_map_new_rows.csv';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });

  const refilter = () => rows.forEach((row) => { const el = elements.get(row.id); if (el) el.tr.hidden = !matchesFilter(row); });
  filterText.addEventListener('input', refilter);
  filterStatus.addEventListener('change', refilter);

  selectReady();
  const fragment = document.createDocumentFragment();
  rows.forEach((row) => fragment.append(buildRow(row)));
  body.append(fragment);
  updateCount();
}());
