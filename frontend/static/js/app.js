/**
 * app.js — Interactive UI logic for ui.html
 * Handles: query submission (streamed agent steps, timeout / cancel / elapsed time),
 *          result rendering (answer, SQL, bar chart, table, raw JSON),
 *          example pills, persistent history, keyboard shortcuts.
 *
 * All text that comes from the API or the database is inserted with
 * textContent, never innerHTML.
 */

const REQUEST_TIMEOUT_MS = 180_000;   // agent limit (120 s) + database + margin
const HISTORY_KEY        = 'ada.queryHistory';
const API_KEY_STORAGE    = 'ada.apiKey';
const HISTORY_MAX        = 8;
const CHART_MIN_ROWS     = 2;
const CHART_MAX_ROWS     = 30;

const $ = id => document.getElementById(id);

let activeRequest = null;   // { controller, timer, ticker, reason }

// ── Helpers ─────────────────────────────────────────────────────────────────
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const numberFormat  = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const compactFormat = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 });

function formatCell(value) {
  if (value === null || value === undefined) return '';
  if (typeof value === 'number') return numberFormat.format(value);
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

// ── API key (only needed when the server sets API_KEYS) ──────────────────────
function getApiKey() {
  try { return localStorage.getItem(API_KEY_STORAGE) || ''; } catch { return ''; }
}

function setApiKey(key) {
  try {
    if (key) localStorage.setItem(API_KEY_STORAGE, key);
    else localStorage.removeItem(API_KEY_STORAGE);
  } catch {
    // Storage disabled: the key cannot be remembered.
  }
}

function showApiKeyForm() {
  $('api-key-form').hidden = false;
  $('api-key-forget').hidden = !getApiKey();
  $('api-key').focus();
}

// ── Char counter & examples ─────────────────────────────────────────────────
function updateChar() {
  $('char-num').textContent = $('query').value.length;
}

function setQuery(text) {
  const textarea = $('query');
  textarea.value = text;
  updateChar();
  textarea.focus();
}

// ── Submit / cancel ─────────────────────────────────────────────────────────
function setBusy(busy) {
  $('submit-btn').disabled = busy;
  $('spinner').style.display = busy ? 'block' : 'none';
  $('btn-text').textContent = busy ? 'Analyzing…' : 'Analyze →';
  $('cancel-btn').hidden = !busy;
  if (!busy) $('progress-note').textContent = '';
}

function startProgress() {
  const started = Date.now();
  const note = $('progress-note');
  const tick = () => {
    const seconds = Math.round((Date.now() - started) / 1000);
    const doing = (activeRequest && activeRequest.step) || 'Working';
    note.textContent = seconds < 10
      ? `${doing}… ${seconds}s`
      : `${doing}… ${seconds}s — local models can take a minute or more.`;
  };
  tick();
  return setInterval(tick, 1000);
}

// ── Live agent steps ────────────────────────────────────────────────────────
function resetSteps() {
  $('agent-steps-list').replaceChildren();
  $('agent-steps-summary').textContent = 'Agent steps';
  $('agent-steps').open = true;
  $('agent-steps').hidden = true;
}

function addStep(event) {
  const list = $('agent-steps-list');
  list.querySelectorAll('.agent-step.current').forEach(li => li.classList.remove('current'));
  const item = el('li', 'agent-step current', event.label);
  if (event.detail) item.appendChild(el('code', 'agent-step-detail', event.detail));
  list.appendChild(item);
  $('agent-steps').hidden = false;
  if (activeRequest) activeRequest.step = event.label;
}

function markStepError(event) {
  const last = $('agent-steps-list').lastElementChild;
  if (!last) return;
  // The agent reads the error and tries again; show it, briefly.
  last.appendChild(el('span', 'agent-step-error', event.detail.replace(/^Error:\s*/, '')));
}

function finishSteps() {
  const list = $('agent-steps-list');
  list.querySelectorAll('.agent-step.current').forEach(li => li.classList.remove('current'));
  const count = list.children.length;
  if (!count) return;
  $('agent-steps-summary').textContent = `Agent steps (${count})`;
  $('agent-steps').open = false;
}

// Reads a text/event-stream response body, calling onEvent with each event's JSON data.
async function readEvents(res, onEvent) {
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n/g, '\n');
    let end;
    while ((end = buffer.indexOf('\n\n')) >= 0) {
      const frame = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const data = frame.split('\n')
        .filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart())
        .join('\n');
      if (data) onEvent(JSON.parse(data));   // lines starting with ':' are keep-alives
    }
  }
}

function cancelQuery(reason = 'cancelled') {
  if (!activeRequest) return;
  activeRequest.reason = reason;
  activeRequest.controller.abort();
}

async function submitQuery() {
  const query = $('query').value.trim();
  if (!query) {
    renderError('Please enter a question first.');
    $('query').focus();
    return;
  }
  if (activeRequest) return;

  const controller = new AbortController();
  activeRequest = {
    controller,
    reason: null,
    step: null,
    timer: setTimeout(() => cancelQuery('timeout'), REQUEST_TIMEOUT_MS),
    ticker: null,
  };
  activeRequest.ticker = startProgress();
  resetSteps();
  setBusy(true);

  try {
    const res = await fetch('/analyze/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(getApiKey() ? { 'X-API-Key': getApiKey() } : {}),
      },
      body: JSON.stringify({ query }),
      signal: controller.signal,
    });

    // Authentication, rate limit and validation errors arrive before the stream starts
    if (!res.ok) {
      const data = await res.json().catch(() => null);
      if (res.status === 401) showApiKeyForm();
      renderError(errorMessage(res, data));
      return;
    }

    let outcome = null;
    await readEvents(res, event => {
      if (event.type === 'step') addStep(event);
      else if (event.type === 'step_error') markStepError(event);
      else outcome = event;   // 'result' or 'error': the last event
    });

    if (outcome && outcome.type === 'result') {
      $('api-key-form').hidden = true;
      renderResult(outcome.result);
      addHistory(query);
    } else if (outcome && outcome.type === 'error') {
      renderError(outcome.detail);
    } else {
      renderError('The connection closed before the analysis finished. Please try again.');
    }
  } catch (err) {
    if (err.name === 'AbortError') {
      renderError(activeRequest.reason === 'timeout'
        ? `No answer after ${REQUEST_TIMEOUT_MS / 1000} seconds. Try a more specific question.`
        : 'Request cancelled.');
    } else {
      renderError('Network error: could not reach the server.');
    }
  } finally {
    clearTimeout(activeRequest.timer);
    clearInterval(activeRequest.ticker);
    activeRequest = null;
    finishSteps();
    setBusy(false);
  }
}

// ── Error message from an API response ──────────────────────────────────────
function errorMessage(res, data) {
  const detail = data && data.detail;
  if (typeof detail === 'string') return detail;
  // FastAPI validation errors: [{ loc, msg, type }, ...]
  if (Array.isArray(detail)) return detail.map(d => d.msg || JSON.stringify(d)).join('\n');
  if (res.status === 503) return 'The service is temporarily unavailable. Please try again shortly.';
  return `Request failed (HTTP ${res.status}).`;
}

// ── Result rendering ────────────────────────────────────────────────────────
function showResultCard(kind, icon, text) {
  $('result-wrap').style.display = 'block';
  $('result-header').className = `result-header ${kind}`;
  $('status-icon').textContent = icon;
  $('status-text').textContent = text;
  const body = $('result-body');
  body.replaceChildren();
  return body;
}

function renderResult(data) {
  const rows    = Array.isArray(data.data) ? data.data : [];
  const total   = data.row_count || rows.length;
  const columns = (data.columns && data.columns.length)
    ? data.columns
    : (rows.length ? Object.keys(rows[0]) : []);

  const suffix = data.sql_used ? ` · ${total} row${total !== 1 ? 's' : ''}` : '';
  const body = showResultCard('success', '✅', 'Analysis Complete' + suffix);

  // 1. Plain-English answer (written by the model)
  body.appendChild(el('div', 'res-answer', data.answer));

  // 2. SQL that was executed
  if (data.sql_used) {
    const sqlWrap = el('div', 'res-sql-wrap');
    sqlWrap.appendChild(el('div', 'res-label', '🔍 SQL Executed'));
    sqlWrap.appendChild(el('pre', 'res-sql', data.sql_used));
    body.appendChild(sqlWrap);
  }

  // 3. Chart (only when the result has a suitable shape)
  const chart = renderChart(columns, rows, data.truncated, total);
  if (chart) body.appendChild(chart);

  // 4. Data table (real rows from the executed query)
  if (data.sql_used && rows.length === 0) {
    body.appendChild(el('div', 'res-label', '📊 The query returned no rows.'));
  }
  if (rows.length > 0) body.appendChild(renderTable(columns, rows, data.truncated, total));

  // 5. Raw JSON toggle
  body.appendChild(renderRawJson(data));

  $('result-wrap').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function renderTable(columns, rows, truncated, total) {
  const wrap = el('div', 'res-table-wrap');
  wrap.appendChild(el('div', 'res-label', truncated
    ? `📊 Result Data (showing ${rows.length} of ${total} rows)`
    : `📊 Result Data (${total} row${total !== 1 ? 's' : ''})`));

  // A column is numeric when every non-empty value is a number: right-align it, header included
  const numeric = new Set(columns.filter(c =>
    rows.some(r => r[c] !== null && r[c] !== undefined) &&
    rows.every(r => r[c] === null || r[c] === undefined || typeof r[c] === 'number')));

  const table = el('table', 'res-table');
  const headRow = el('tr');
  columns.forEach(c => headRow.appendChild(el('th', numeric.has(c) ? 'num' : null, c)));
  table.appendChild(el('thead')).appendChild(headRow);

  const tbody = el('tbody');
  rows.forEach(row => {
    const tr = el('tr');
    columns.forEach(c => {
      const td = el('td', numeric.has(c) ? 'num' : null, formatCell(row[c]));
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  wrap.appendChild(table);
  return wrap;
}

function renderRawJson(data) {
  const wrap = el('div', 'res-json-wrap');
  const toggle = el('button', 'res-json-toggle link-btn', '» Raw JSON');
  toggle.type = 'button';
  toggle.setAttribute('aria-expanded', 'false');
  const pre = el('pre', 'res-json', JSON.stringify(data, null, 2));
  pre.hidden = true;
  toggle.addEventListener('click', () => {
    pre.hidden = !pre.hidden;
    toggle.setAttribute('aria-expanded', String(!pre.hidden));
  });
  wrap.append(toggle, pre);
  return wrap;
}

function renderError(msg) {
  const body = showResultCard('error', '❌', 'Error');
  body.appendChild(el('div', 'res-answer error', msg));
  $('result-wrap').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

// ── Bar chart ───────────────────────────────────────────────────────────────
// Drawn only for "one label column + one non-negative numeric column" results
// with 2–30 rows, in query order. Single series: one color, no legend box,
// only the largest value is labeled; every value is in the tooltip and the table.
function chartShape(columns, rows) {
  if (columns.length !== 2 || rows.length < CHART_MIN_ROWS || rows.length > CHART_MAX_ROWS) return null;
  const isNumeric = c => rows.every(r => typeof r[c] === 'number' && r[c] >= 0);
  const [a, b] = columns;
  if (isNumeric(b) && !isNumeric(a)) return { label: a, value: b };
  if (isNumeric(a) && !isNumeric(b)) return { label: b, value: a };
  return null;
}

function niceMax(max) {
  if (max <= 0) return 1;
  const step = Math.pow(10, Math.floor(Math.log10(max)));
  for (const m of [1, 2, 2.5, 5, 10]) {
    if (m * step >= max) return m * step;
  }
  return 10 * step;
}

function renderChart(columns, rows, truncated, total) {
  const shape = chartShape(columns, rows);
  if (!shape) return null;

  const values = rows.map(r => r[shape.value]);
  const max    = niceMax(Math.max(...values));
  const maxIdx = values.indexOf(Math.max(...values));

  const wrap = el('figure', 'res-chart');
  const caption = truncated
    ? `📈 ${shape.value} by ${shape.label} (first ${rows.length} of ${total} rows)`
    : `📈 ${shape.value} by ${shape.label}`;
  wrap.appendChild(el('figcaption', 'res-label', caption));

  const plot = el('div', 'chart-plot');
  rows.forEach((row, i) => {
    const value = values[i];
    const label = formatCell(row[shape.label]);

    const item = el('div', 'chart-row');
    item.tabIndex = 0;
    item.setAttribute('aria-label', `${label}: ${formatCell(value)}`);
    item.appendChild(el('span', 'chart-cat', label));

    const track = el('span', 'chart-track');
    const bar = el('span', 'chart-bar');
    bar.style.width = `${(value / max) * 100}%`;
    track.appendChild(bar);
    if (i === maxIdx) {
      const valueLabel = el('span', 'chart-value', formatCell(value));
      valueLabel.style.left = `${(value / max) * 100}%`;
      track.appendChild(valueLabel);
    }
    item.appendChild(track);

    const show = () => showTooltip(item, formatCell(value), `${shape.label}: ${label}`);
    item.addEventListener('pointerenter', show);
    item.addEventListener('focus', show);
    item.addEventListener('pointerleave', hideTooltip);
    item.addEventListener('blur', hideTooltip);
    plot.appendChild(item);
  });
  wrap.appendChild(plot);

  // Recessive value axis: 0, 25 %, 50 %, 75 %, 100 % of the rounded maximum
  const axis = el('div', 'chart-axis');
  axis.appendChild(el('span', 'chart-cat'));
  const ticks = el('span', 'chart-ticks');
  [0, 0.25, 0.5, 0.75, 1].forEach(f => {
    const tick = el('span', 'chart-tick', compactFormat.format(max * f));
    tick.style.left = `${f * 100}%`;
    ticks.appendChild(tick);
  });
  axis.appendChild(ticks);
  wrap.appendChild(axis);
  return wrap;
}

function showTooltip(anchor, value, label) {
  const tip = $('chart-tooltip');
  tip.replaceChildren(el('strong', null, value), el('span', null, label));
  tip.hidden = false;
  const bar = anchor.querySelector('.chart-bar').getBoundingClientRect();
  const left = Math.min(bar.right + 8, window.innerWidth - tip.offsetWidth - 8);
  tip.style.left = `${Math.max(8, left) + window.scrollX}px`;
  tip.style.top  = `${bar.top + bar.height / 2 - tip.offsetHeight / 2 + window.scrollY}px`;
}

function hideTooltip() {
  $('chart-tooltip').hidden = true;
}

// ── Persistent query history ────────────────────────────────────────────────
function loadHistory() {
  try {
    const items = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]');
    return Array.isArray(items) ? items.filter(q => typeof q === 'string').slice(0, HISTORY_MAX) : [];
  } catch {
    return [];
  }
}

function saveHistory(items) {
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(items));
  } catch {
    // Storage disabled or full: history simply isn't kept.
  }
}

function renderHistory(items) {
  $('history-section').hidden = items.length === 0;
  const list = $('history-list');
  list.replaceChildren();
  items.forEach(q => {
    const item = el('button', 'history-item', q);
    item.type = 'button';
    item.addEventListener('click', () => setQuery(q));
    list.appendChild(item);
  });
}

function addHistory(query) {
  const items = [query, ...loadHistory().filter(q => q !== query)].slice(0, HISTORY_MAX);
  saveHistory(items);
  renderHistory(items);
}

// ── Wiring ──────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  const textarea = $('query');
  textarea.addEventListener('input', updateChar);
  // Enter submits, Shift+Enter inserts a new line
  textarea.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      submitQuery();
    }
  });

  $('submit-btn').addEventListener('click', submitQuery);
  $('cancel-btn').addEventListener('click', () => cancelQuery('cancelled'));
  document.querySelectorAll('.pill').forEach(p => p.addEventListener('click', () => setQuery(p.textContent.trim())));

  $('api-key-form').addEventListener('submit', e => {
    e.preventDefault();
    const key = $('api-key').value.trim();
    if (!key) return;
    setApiKey(key);
    $('api-key').value = '';
    $('api-key-form').hidden = true;
    submitQuery();
  });
  $('api-key-forget').addEventListener('click', () => {
    setApiKey('');
    $('api-key-forget').hidden = true;
    $('api-key').focus();
  });

  $('history-clear').addEventListener('click', () => {
    saveHistory([]);
    renderHistory([]);
  });
  renderHistory(loadHistory());
  // The tooltip is placed in page coordinates, so it stays put while scrolling
  // (focus moves scroll the page); only a layout change makes it stale.
  window.addEventListener('resize', hideTooltip);
});
