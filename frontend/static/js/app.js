/**
 * app.js — Interactive UI logic for ui.html
 * Handles: query submission, JSON result rendering,
 *          example pills, history, keyboard shortcuts.
 */

const queryHistory = [];

// ── Char counter ────────────────────────────────────────────────────────────
function updateChar() {
  document.getElementById('char-num').textContent =
    document.getElementById('query').value.length;
}

// ── Example pill click ───────────────────────────────────────────────────────
function useExample(el) {
  const textarea = document.getElementById('query');
  textarea.value = el.textContent.trim();
  updateChar();
  textarea.focus();
}

// ── Submit query ─────────────────────────────────────────────────────────────
async function submitQuery() {
  const query = document.getElementById('query').value.trim();
  if (!query) {
    alert('Please enter a query first.');
    return;
  }

  const btn     = document.getElementById('submit-btn');
  const spinner = document.getElementById('spinner');
  const btnText = document.getElementById('btn-text');

  btn.disabled = true;
  spinner.style.display = 'block';
  btnText.textContent = 'Analyzing…';

  try {
    const res = await fetch('/analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query }),
    });

    const data = await res.json().catch(() => null);

    if (res.ok && data) {
      renderResult(data);
      addHistory(query);
    } else {
      renderError(errorMessage(res, data));
    }
  } catch (err) {
    renderError('Network error: ' + err.message);
  } finally {
    btn.disabled = false;
    spinner.style.display = 'none';
    btnText.textContent = 'Analyze →';
  }
}

// ── Render structured JSON result ────────────────────────────────────────────
function renderResult(data) {
  const wrap   = document.getElementById('result-wrap');
  const header = document.getElementById('result-header');
  const body   = document.getElementById('result-body');

  // Header
  wrap.style.display = 'block';
  header.className   = 'result-header success';
  document.getElementById('status-icon').textContent = '✅';

  const rowSuffix = data.row_count > 0
    ? ` · ${data.row_count} row${data.row_count !== 1 ? 's' : ''}`
    : '';
  document.getElementById('status-text').textContent = 'Analysis Complete' + rowSuffix;

  body.innerHTML = '';

  // 1. Plain-English answer
  const answerBox = document.createElement('div');
  answerBox.className   = 'res-answer';
  answerBox.textContent = data.answer;
  body.appendChild(answerBox);

  // 2. SQL block
  if (data.sql_used) {
    const sqlWrap = document.createElement('div');
    sqlWrap.className = 'res-sql-wrap';

    const label = document.createElement('div');
    label.className   = 'res-label';
    label.textContent = '🔍 SQL Executed';
    sqlWrap.appendChild(label);

    const pre = document.createElement('pre');
    pre.className   = 'res-sql';
    pre.textContent = data.sql_used;
    sqlWrap.appendChild(pre);

    body.appendChild(sqlWrap);
  }

  // 3. Data table (rows come from the executed query, not from the LLM)
  const rows = data.data || [];
  const keys = (data.columns && data.columns.length)
    ? data.columns
    : (rows.length ? Object.keys(rows[0]) : []);

  if (data.sql_used && rows.length === 0) {
    const empty = document.createElement('div');
    empty.className   = 'res-label';
    empty.textContent = '📊 The query returned no rows.';
    body.appendChild(empty);
  }

  if (rows.length > 0) {
    const tableWrap = document.createElement('div');
    tableWrap.className = 'res-table-wrap';

    const label = document.createElement('div');
    label.className   = 'res-label';
    const total = data.row_count || rows.length;
    label.textContent = data.truncated
      ? `📊 Result Data (showing ${rows.length} of ${total} rows)`
      : `📊 Result Data (${total} row${total !== 1 ? 's' : ''})`;
    tableWrap.appendChild(label);

    const table = document.createElement('table');
    table.className = 'res-table';

    // thead
    const thead = document.createElement('thead');
    const hrow  = document.createElement('tr');
    keys.forEach(k => {
      const th = document.createElement('th');
      th.textContent = k;
      hrow.appendChild(th);
    });
    thead.appendChild(hrow);
    table.appendChild(thead);

    // tbody
    const tbody = document.createElement('tbody');
    data.data.forEach(row => {
      const tr = document.createElement('tr');
      keys.forEach(k => {
        const td = document.createElement('td');
        td.textContent = row[k] ?? '';
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    tableWrap.appendChild(table);
    body.appendChild(tableWrap);
  }

  // 4. Raw JSON toggle
  const jsonWrap   = document.createElement('div');
  jsonWrap.className = 'res-json-wrap';

  const toggle = document.createElement('div');
  toggle.className   = 'res-json-toggle';
  toggle.textContent = '» Raw JSON (click to toggle)';

  const jsonPre = document.createElement('pre');
  jsonPre.className   = 'res-json';
  jsonPre.textContent = JSON.stringify(data, null, 2);

  toggle.addEventListener('click', () => {
    jsonPre.style.display = jsonPre.style.display === 'none' ? 'block' : 'none';
  });

  jsonWrap.appendChild(toggle);
  jsonWrap.appendChild(jsonPre);
  body.appendChild(jsonWrap);

  wrap.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

// ── Error message from an API response ───────────────────────────────────────
function errorMessage(res, data) {
  const detail = data && data.detail;
  if (typeof detail === 'string') return detail;
  // FastAPI validation errors: [{ loc, msg, type }, ...]
  if (Array.isArray(detail)) return detail.map(d => d.msg || JSON.stringify(d)).join('\n');
  if (res.status === 503) return 'The service is temporarily unavailable. Please try again shortly.';
  return `Request failed (HTTP ${res.status}).`;
}

// ── Render error ─────────────────────────────────────────────────────────────
function renderError(msg) {
  const wrap   = document.getElementById('result-wrap');
  const header = document.getElementById('result-header');
  const body   = document.getElementById('result-body');

  wrap.style.display   = 'block';
  header.className     = 'result-header error';
  document.getElementById('status-icon').textContent = '❌';
  document.getElementById('status-text').textContent = 'Error';

  body.innerHTML = '';
  const errBox = document.createElement('div');
  errBox.className        = 'res-answer';
  errBox.style.borderColor = 'var(--error)';
  errBox.style.background  = '#fff5f5';
  errBox.style.color       = 'var(--error)';
  errBox.textContent      = msg;
  body.appendChild(errBox);

  wrap.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

// ── Query history ─────────────────────────────────────────────────────────────
function addHistory(query) {
  if (queryHistory.includes(query)) return;
  queryHistory.unshift(query);
  if (queryHistory.length > 6) queryHistory.pop();

  const section = document.getElementById('history-section');
  const list    = document.getElementById('history-list');
  section.style.display = 'block';
  list.innerHTML = '';

  queryHistory.forEach(q => {
    const item = document.createElement('div');
    item.className   = 'history-item';
    item.textContent = q;
    item.addEventListener('click', () => {
      document.getElementById('query').value = q;
      updateChar();
    });
    list.appendChild(item);
  });
}

// ── Keyboard shortcut: Enter submits, Shift+Enter = newline ──────────────────
document.getElementById('query').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    submitQuery();
  }
});
