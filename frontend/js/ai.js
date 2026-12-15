// AI Analyst page. Loaded before app.js, which calls initAiPage(), openAiPage(),
// resetAiChat() and cancelAiRequest(). Shared state such as datasetId lives in app.js.
const AI_MAX_QUESTION = 1000;
const AI_HISTORY_MESSAGES = 6;
const AI_HISTORY_CHARS = 2000;
const AI_TIMEOUT_MS = 100 * 1000;
const AI_CONSENT_KEY = 'datapilot_ai_consent';

let aiTurns = [];          // Kept in memory only: { question, status, answer, element }
let aiPending = null;      // The single request in progress.
let aiConfigured = null;   // null until /ai/status has answered.
let aiConsentGiven = false;
let aiQuestionAwaitingConsent = null;

/* ---------- Pure helpers (tested in Node) ---------- */

// Reads a pipe table starting at lines[start], or returns null if it is not a well-formed one.
function readAiTable(lines, start) {
  const cells = line => line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '')
    .split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, '|'));
  if (!lines[start].includes('|') || !lines[start + 1]?.includes('|')) return null;
  const header = cells(lines[start]), divider = cells(lines[start + 1]);
  if (divider.length !== header.length || !divider.every(cell => /^:?-+:?$/.test(cell))) return null;
  let end = start + 2;
  while (end < lines.length && lines[end].includes('|')) end += 1;
  const rows = lines.slice(start + 2, end).map(cells);
  return rows.every(row => row.length === header.length) ? { header, rows, end } : null;
}

// Escapes first, then adds back only bold, inline code, lists, line breaks and simple
// tables. Headings become bold text.
function formatAiText(text) {
  const inline = line => line
    // Hide asterisks inside code so bold can never start or end there.
    .replace(/`([^`]+)`/g, (_, code) => `<code>${code.replace(/\*/g, '&#42;')}</code>`)
    .replace(/\*\*(?=\S)(.+?)\*\*/g, '<strong>$1</strong>');
  const html = [];
  let list = null, paragraph = [];
  const closeParagraph = () => {
    if (paragraph.length) html.push(`<p>${paragraph.join('<br>')}</p>`);
    paragraph = [];
  };
  const closeList = () => {
    if (list) html.push(`<${list.tag}${list.start > 1 ? ` start="${list.start}"` : ''}>${list.items.map(item => `<li>${item}</li>`).join('')}</${list.tag}>`);
    list = null;
  };
  const lines = esc(text).split(/\r?\n/);
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    const table = readAiTable(lines, index);
    if (table) {
      closeParagraph(); closeList();
      const row = (items, tag) => `<tr>${items.map(item => `<${tag}>${inline(item)}</${tag}>`).join('')}</tr>`;
      html.push(`<div class="table-wrap" tabindex="0" role="region" aria-label="Table"><table class="table"><thead>${row(table.header, 'th')}</thead><tbody>${table.rows.map(items => row(items, 'td')).join('')}</tbody></table></div>`);
      index = table.end - 1;
      continue;
    }
    const heading = line.trim().match(/^#{1,6}\s+(.+)$/);
    if (heading) {
      closeParagraph(); closeList();
      html.push(`<p><strong>${inline(heading[1].replace(/\s#+$/, '').replace(/\*\*/g, ''))}</strong></p>`);
      continue;
    }
    const bullet = line.match(/^\s*[-*•]\s+(.+)$/), number = line.match(/^\s*(\d{1,3})[.)]\s+(.+)$/);
    if (bullet || number) {
      const tag = bullet ? 'ul' : 'ol';
      closeParagraph();
      if (list?.tag !== tag) { closeList(); list = { tag, start: number ? Number(number[1]) : 1, items: [] }; }
      list.items.push(inline(bullet ? bullet[1] : number[2]));
    } else {
      closeList();
      if (line.trim()) paragraph.push(inline(line)); else closeParagraph();
    }
  }
  closeParagraph(); closeList();
  return html.join('');
}

// Cuts by character, not UTF-16 unit, so an emoji is never split into invalid text.
function buildAiHistory(turns) {
  return turns.filter(turn => turn.status === 'done')
    .flatMap(turn => [{ role: 'user', content: turn.question }, { role: 'assistant', content: turn.answer }])
    .slice(-AI_HISTORY_MESSAGES)
    .map(message => ({ ...message, content: Array.from(message.content).slice(0, AI_HISTORY_CHARS).join('') }));
}

// Uses the /eda result, so every question refers to columns that really contain values.
function buildStarterQuestions(eda) {
  const usable = name => name.length <= 60 && !/[\r\n"]/.test(name);
  const calendar = /(^|[^a-z])(year|quarter|month|week|day|hour|lat|latitude|lon|lng|longitude)([^a-z]|$)/i;
  const averaged = /(^|[^a-z])(rate|ratio|percent|percentage|pct|price|age|score|rating|avg|average|mean|temperature)([^a-z]|$)/i;
  const numerical = eda.numerical || {}, categorical = eda.categorical || {}, dates = eda.dates || {};
  const measures = Object.keys(numerical).filter(name => usable(name) && numerical[name].count > 0 && !calendar.test(name));
  const texts = Object.keys(categorical).filter(name => usable(name) && categorical[name].unique > 0);
  const category = texts.find(name => categorical[name].unique >= 2 && categorical[name].unique <= 50);
  const date = Object.keys(dates).find(name => usable(name) && dates[name].range_days >= 1);
  const measure = measures[0];
  const kind = measure && averaged.test(measure) ? 'average' : 'total';
  const questions = [];

  if (category && measure) questions.push(`Which "${category}" has the highest ${kind} "${measure}"?`);
  else if (category) questions.push(`How many rows are there for each "${category}"?`);
  if (date) {
    const period = dates[date].range_days >= 60 ? 'month' : 'day';
    questions.push(measure
      ? `Show the ${kind} "${measure}" per ${period} of "${date}" with a line chart.`
      : `How many rows are there per ${period} of "${date}"?`);
  }
  const pairs = measures.flatMap((a, index) => measures.slice(index + 1).map(b => [a, b]));
  const pair = pairs.find(([a, b]) => typeof eda.correlation?.[a]?.[b] === 'number');
  if (pair) questions.push(`How strongly are "${pair[0]}" and "${pair[1]}" correlated?`);
  else if (measure) questions.push(`What are the average, lowest and highest "${measure}"?`);
  questions.push('Are there any data quality issues I should know about?');
  if (questions.length < 3 && texts.length) questions.push(`How many different values does "${texts[0]}" have?`);
  if (questions.length < 3) questions.push('How many rows and columns are in this dataset?');
  return questions.slice(0, 4);
}

// Enter sends, except with Shift or while an input method is composing text.
function isAiSendKey(event) {
  return event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229;
}

// Adds separators to calculated figures only; group labels such as a year stay as they are.
function formatAiCell(value, isFigure, isPercent = false) {
  if (value === null || value === undefined) return '—';
  if (typeof value !== 'number' || !isFigure) return String(value);
  return value.toLocaleString('en-US', { maximumFractionDigits: 20 }) + (isPercent ? '%' : '');
}

const AI_ERRORS = {
  ai_not_configured: { message: 'AI questions are not set up on this server yet.' },
  ai_invalid_key: { message: 'DeepSeek rejected the API key. Check DEEPSEEK_API_KEY in backend/.env, then restart the backend.' },
  ai_insufficient_balance: { message: 'The DeepSeek account has no remaining balance. Top it up, then try again.', retry: true },
  ai_rate_limited: { message: 'DeepSeek is receiving too many requests. Wait a moment, then try again.', retry: true },
  ai_busy: { message: 'Other questions are still being answered. Wait a moment, then try again.', retry: true },
  ai_timeout: { message: 'The answer took too long. Try again, or ask a simpler question.', retry: true },
  ai_connection_failed: { message: 'The server could not reach DeepSeek. Check its internet connection, then try again.', retry: true },
  ai_bad_request: { message: 'DeepSeek could not process the request. Check DEEPSEEK_MODEL and DEEPSEEK_BASE_URL in backend/.env.' },
  ai_unavailable: { message: 'DeepSeek is temporarily unavailable. Try again shortly.', retry: true },
  ai_bad_response: { message: 'DeepSeek returned an empty or unreadable answer. Try again.', retry: true },
  ai_internal_error: { message: 'Something went wrong while answering. Try again, or rephrase the question.', retry: true },
  worksheet_changed: { message: 'The active worksheet was changed elsewhere, so this question was not answered. Reload the dataset to continue.', reload: true },
  dataset_not_found: { message: 'This dataset is no longer available. Upload it again.' }
};

// reason is set when this page stopped the request itself.
function describeAiError(error, reason = null) {
  if (reason === 'cancelled') return { message: 'Cancelled. DeepSeek may still count tokens for work it had already started.', retry: true };
  if (reason === 'timeout') return AI_ERRORS.ai_timeout;
  if (reason === 'dataset') return { message: 'Stopped because the dataset was being changed.', retry: true };
  if (Object.hasOwn(AI_ERRORS, error?.code ?? '')) return AI_ERRORS[error.code];
  if (error?.status === 422) return { message: 'The question was not accepted. Shorten or rephrase it.' };
  if (error?.status) return { message: 'The question could not be answered. Try again.', retry: true };
  return { message: 'Could not reach the DataPilot backend. Check that it is running, then try again.', retry: true };
}

function describeAiFilters(filters) {
  const operators = { eq: '=', ne: '≠', gt: '>', gte: '≥', lt: '<', lte: '≤', in: 'is one of', contains: 'contains', is_missing: 'is missing', not_missing: 'is not missing' };
  const value = item => Array.isArray(item) ? item.map(value).join(', ') : typeof item === 'string' ? `"${item}"` : String(item);
  return (filters || []).map(item => `${item.column} ${operators[item.operator]}${item.value === undefined || item.value === null ? '' : ` ${value(item.value)}`}`);
}

// Shows the server's first, last, highest and lowest figures for a result grouped by date.
function renderAiDateSummary(summary, labels) {
  const group = label => Array.isArray(label) ? label.join(', ') : String(label);
  const describe = item => {
    if (!item) return '—';
    const groups = item.groups || [item.group], more = (item.group_count || 1) - groups.length;
    return `${formatAiCell(item.value, true)} (${groups.map(group).join('; ')}${more > 0 ? ` and ${more} more` : ''})`;
  };
  const kinds = [['first', 'First'], ['last', 'Last'], ['highest', 'Highest'], ['lowest', 'Lowest']]
    .filter(([key]) => Object.values(summary.metrics).some(item => key in item));
  const empty = Object.entries(summary.metrics).filter(([, item]) => item.empty_groups)
    .map(([name, item]) => `<p>${esc(labels[name] ?? name)}: ${item.empty_groups} ${item.empty_groups === 1 ? 'group has' : 'groups have'} no value.</p>`).join('');
  return `<p>Key figures across all ${Number(summary.groups_covered).toLocaleString('en-US')} dated groups:</p>
    <div class="table-wrap" tabindex="0" role="region" aria-label="Key figures"><table class="table ai-summary"><thead><tr><th scope="col">Figure</th>${kinds.map(([, title]) => `<th scope="col">${title}</th>`).join('')}</tr></thead><tbody>${Object.entries(summary.metrics).map(([name, item]) => `<tr><th scope="row">${esc(labels[name] ?? name)}</th>${kinds.map(([key]) => `<td>${esc(describe(item[key]))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>
    ${empty}${summary.groups_without_date ? '<p>Rows without a readable date are not included in these key figures.</p>' : ''}`;
}

function renderAiEvidence(item) {
  const { result, labels } = item, filters = describeAiFilters(item.arguments.filters);
  const groupCount = (item.arguments.group_by || []).length;
  const columns = result.columns.map((name, index) => ({
    name, label: labels[name] ?? name, isFigure: index >= groupCount, isPercent: index >= groupCount && !Object.hasOwn(result.overall, name)
  }));
  const cell = (value, column) => `<td${column.isFigure ? ' class="ai-number"' : ''}>${esc(formatAiCell(value, column.isFigure, column.isPercent))}</td>`;
  const join = list => list.map(column => column.label).join(', ');
  const metrics = join(columns.filter(column => column.isFigure && !column.isPercent));
  const title = groupCount ? `${metrics} by ${join(columns.slice(0, groupCount))}` : metrics;
  const overall = groupCount && result.rows.length
    ? `<tfoot><tr>${columns.map((column, index) => index === 0 ? '<th scope="row">All matched rows</th>' : column.isFigure && !column.isPercent ? cell(result.overall[column.name], column) : '<td></td>').join('')}</tr></tfoot>` : '';
  const whole = value => Number(value).toLocaleString('en-US');
  return `<div class="ai-evidence"><h5>${esc(title)}</h5>
    <p>Filters: ${filters.length ? filters.map(filter => `<span class="ai-filter">${esc(filter)}</span>`).join(' ') : 'none'}</p>
    <p>Rows used: ${whole(result.rows_matched)} of ${whole(result.rows_total)}</p>
    ${result.truncated ? `<p class="ai-truncated">Partial list: showing ${whole(result.returned_groups)} of ${whole(result.total_groups)} groups. The “All matched rows” figures still cover everything.</p>` : ''}
    ${result.date_summary ? renderAiDateSummary(result.date_summary, labels) : ''}
    ${result.rows.length ? `<div class="table-wrap" tabindex="0" role="region" aria-label="${esc(title)}"><table class="table"><thead><tr>${columns.map(column => `<th scope="col"${column.isFigure ? ' class="ai-number"' : ''}>${esc(column.label)}</th>`).join('')}</tr></thead><tbody>${result.rows.map(row => `<tr>${columns.map(column => cell(row[column.name], column)).join('')}</tr>`).join('')}</tbody>${overall}</table></div>` : '<p>No rows matched, so there is nothing to list.</p>'}</div>`;
}

function renderAiAnswer(result) {
  const other = { get_quality: 'data quality check', get_statistics: 'column statistics' };
  const extra = [...new Set(result.tools_used.filter(name => other[name]).map(name => other[name]))];
  const notes = extra.length ? `<p>Also used: ${extra.join(', ')} for the whole worksheet.</p>` : '';
  const none = result.tools_used.length ? '' : '<p>No calculation was run for this answer. Treat any figures in it with caution.</p>';
  const usage = result.usage, whole = value => Number(value).toLocaleString('en-US');
  return `<div class="ai-text">${formatAiText(result.answer)}</div>
    <div class="ai-charts"></div>
    ${result.warnings.length ? `<div class="ai-warnings"><b>Please note</b><ul>${result.warnings.map(text => `<li>${esc(text)}</li>`).join('')}</ul></div>` : ''}
    <details class="ai-details"><summary>How this was calculated</summary>${result.evidence.map(renderAiEvidence).join('')}${notes}${none}</details>
    <div class="ai-usage">${whole(usage.input_tokens)} input + ${whole(usage.output_tokens)} output tokens · ${whole(usage.model_calls)} model ${usage.model_calls === 1 ? 'call' : 'calls'}</div>`;
}

/* ---------- Page ---------- */

function hasAiConsent() {
  if (aiConsentGiven) return true;
  try { return sessionStorage.getItem(AI_CONSENT_KEY) === 'yes'; }
  catch { return false; }
}

function syncAiControls() {
  const input = $('ai-input'), blocked = aiConfigured === false;
  input.disabled = blocked;
  $('ai-counter').textContent = `${input.value.length} / ${AI_MAX_QUESTION}`;
  $('ai-send').disabled = blocked || Boolean(aiPending) || !input.value.trim();
  $('ai-clear').disabled = !aiTurns.length;
  $('ai-setup').hidden = !blocked;
  $('ai-progress').hidden = !aiPending;
  $('ai-starters').hidden = blocked || aiTurns.length > 0;
}

async function checkAiStatus() {
  try { aiConfigured = Boolean((await (await api('/ai/status')).json()).configured); }
  catch { aiConfigured = null; }  // Unknown: let the question itself report the problem.
  syncAiControls();
}

function openAiPage() {
  if (aiConfigured !== true) checkAiStatus();
}

function removeAiTurn(turn) {
  turn.element.querySelectorAll('.ai-chart').forEach(chart => { if (window.Plotly && chart.data) Plotly.purge(chart); });
  turn.element.remove();
  aiTurns = aiTurns.filter(item => item !== turn);
}

function stopAiTimers(request) {
  clearInterval(request.ticker);
  clearTimeout(request.timeout);
}

// Stops the request but keeps the conversation; askAi() then shows why it stopped.
function cancelAiRequest(reason) {
  if (!aiPending) return;
  aiPending.reason ??= reason;
  aiPending.controller.abort();
}

function clearAiChat() {
  const request = aiPending;
  aiPending = null;  // A late response sees that it is no longer the current request.
  if (request) { stopAiTimers(request); request.controller.abort(); }
  [...aiTurns].forEach(removeAiTurn);
  aiQuestionAwaitingConsent = null;
  if ($('ai-consent').open) $('ai-consent').close();
  $('ai-live').textContent = '';
  syncAiControls();
}

// Called whenever the active dataset or worksheet is replaced or removed.
function resetAiChat(eda = null) {
  clearAiChat();
  $('ai-input').value = '';
  $('ai-context').textContent = datasetId
    ? `Analyzing ${$('dataset-name').textContent}${selectedWorksheet ? ` · worksheet ${selectedWorksheet}` : ''}` : '';
  $('ai-starters').innerHTML = eda ? '<span>Try asking</span>' + buildStarterQuestions(eda)
    .map(question => `<button type="button" class="ai-starter">${esc(question)}</button>`).join('') : '';
  syncAiControls();
}

async function renderAiCharts(turn, charts) {
  for (const figure of charts) {
    const chart = document.createElement('div');
    chart.className = 'ai-chart';
    turn.element.querySelector('.ai-charts').append(chart);
    try {
      await renderPlotlyChart(chart, figure, { scrollZoom: false });  // Keep page scrolling over charts.
      if (!chart.isConnected) { Plotly.purge(chart); return; }
    } catch {
      chart.className = 'ai-chart-error';
      chart.textContent = 'This chart could not be displayed. The figures are listed below.';
    }
  }
}

function showAiError(turn, problem) {
  turn.status = 'failed';
  const body = turn.element.querySelector('.ai-answer');
  body.classList.add('ai-failed');
  body.innerHTML = `<p>${esc(problem.message)}</p>${problem.retry ? '<button type="button" class="outline-button ai-retry">Retry</button>' : ''}${problem.reload ? '<button type="button" class="outline-button ai-reload">Reload dataset</button>' : ''}`;
  body.querySelector('.ai-retry')?.addEventListener('click', () => {
    if (aiPending) return;
    removeAiTurn(turn);
    askAi(turn.question);
  });
  body.querySelector('.ai-reload')?.addEventListener('click', restoreDataset);
  $('ai-live').textContent = problem.message;
}

async function askAi(rawQuestion) {
  const question = rawQuestion.trim();
  if (!question || aiPending || !datasetId || aiConfigured === false) return;
  if (!hasAiConsent()) {
    aiQuestionAwaitingConsent = question;
    if (!$('ai-consent').open) $('ai-consent').showModal();
    return;
  }
  const history = buildAiHistory(aiTurns);
  const turn = { question, status: 'pending', answer: '', element: document.createElement('article') };
  turn.element.className = 'ai-turn';
  turn.element.innerHTML = `<div class="ai-question"><span class="visually-hidden">You asked: </span>${esc(question)}</div><div class="ai-answer"><p class="ai-waiting">Working on it…</p></div>`;
  aiTurns.push(turn);
  $('ai-messages').append(turn.element);

  const request = { controller: new AbortController(), reason: null };
  const capturedId = datasetId, operationId = datasetOperationId, started = Date.now();
  aiPending = request;
  const showElapsed = () => { $('ai-elapsed').textContent = `${Math.floor((Date.now() - started) / 1000)} s`; };
  showElapsed();
  request.ticker = setInterval(showElapsed, 1000);
  request.timeout = setTimeout(() => { if (aiPending === request) cancelAiRequest('timeout'); }, AI_TIMEOUT_MS);
  if ($('ai-input').value.trim() === question) $('ai-input').value = '';
  $('ai-live').textContent = 'Working on your question.';
  syncAiControls();
  turn.element.scrollIntoView({ block: 'nearest' });

  let result = null, problem = null;
  try {
    result = await apiJson(`/dataset/${encodeURIComponent(capturedId)}/ask`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: request.controller.signal,
      body: JSON.stringify({ question, history, expected_sheet: selectedWorksheet })
    }, operationId, { id: capturedId });
  } catch (error) {
    if (error.code === 'ai_not_configured') aiConfigured = false;
    problem = describeAiError(error, request.reason);
  }
  // The chat was cleared or belongs to another dataset or worksheet: show nothing.
  if (aiPending !== request || datasetId !== capturedId) return;
  stopAiTimers(request);
  aiPending = null;
  if (problem) showAiError(turn, problem);
  else {
    turn.status = 'done';
    turn.answer = result.answer;
    turn.element.querySelector('.ai-answer').innerHTML = renderAiAnswer(result);
    $('ai-live').textContent = `Answer: ${result.answer}`;
  }
  syncAiControls();
  if (result) await renderAiCharts(turn, result.charts);
  if (turn.element.isConnected && !turn.element.closest('.page-view').hidden) turn.element.scrollIntoView({ block: 'nearest' });
}

function initAiPage() {
  const input = $('ai-input'), consent = $('ai-consent');
  input.addEventListener('input', syncAiControls);
  input.addEventListener('keydown', event => {
    if (!isAiSendKey(event)) return;
    event.preventDefault();
    askAi(input.value);
  });
  $('ai-form').addEventListener('submit', event => { event.preventDefault(); askAi(input.value); });
  $('ai-cancel').addEventListener('click', () => { cancelAiRequest('cancelled'); input.focus(); });
  $('ai-clear').addEventListener('click', () => { clearAiChat(); input.focus(); });
  $('ai-check').addEventListener('click', checkAiStatus);
  $('ai-starters').addEventListener('click', event => {
    const starter = event.target.closest('.ai-starter');
    if (starter) askAi(starter.textContent);
  });
  consent.querySelector('.modal-cancel').addEventListener('click', () => consent.close());
  consent.querySelector('.modal-confirm').addEventListener('click', () => {
    aiConsentGiven = true;
    try { sessionStorage.setItem(AI_CONSENT_KEY, 'yes'); }
    catch { /* Remembered until the page reloads instead. */ }
    const question = aiQuestionAwaitingConsent;
    consent.close();
    if (question) askAi(question);
  });
  consent.addEventListener('close', () => { aiQuestionAwaitingConsent = null; });
  document.body.append(consent);
  syncAiControls();
}

if (typeof module !== 'undefined') {
  module.exports = { formatAiText, buildAiHistory, buildStarterQuestions, isAiSendKey, formatAiCell,
    AI_ERRORS, describeAiError, renderAiDateSummary, renderAiEvidence, renderAiAnswer };
}
