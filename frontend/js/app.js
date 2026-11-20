const API = window.DATAPILOT_API || 'http://127.0.0.1:8000/api';
let datasetId = null;
let profileData = null;
let uploadElement = null;
let chartMessageElement = null;
let chartRequestId = 0;
let datasetOperationId = 0;
let chartRenderQueue = Promise.resolve();
let deletionInProgress = false;
let worksheetNames = [];
let selectedWorksheet = null;
const DATASET_STORAGE_KEY = 'datapilot_dataset_id';
const $ = id => document.getElementById(id);
const dropzone = $('dropzone');
const input = $('file-input');

// File selection remains attached to the upload component as it moves between SPA views.
$('browse').addEventListener('click', event => { event.stopPropagation(); input.click(); });
dropzone.addEventListener('click', event => { if (event.target.id !== 'browse') input.click(); });
input.addEventListener('change', () => input.files[0] && upload(input.files[0]));
['dragenter', 'dragover'].forEach(type => dropzone.addEventListener(type, event => {
  event.preventDefault(); dropzone.classList.add('dragover');
}));
['dragleave', 'drop'].forEach(type => dropzone.addEventListener(type, event => {
  event.preventDefault(); dropzone.classList.remove('dragover');
}));
dropzone.addEventListener('drop', event => { const file = event.dataTransfer.files[0]; if (file) upload(file); });

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));
}

class StaleDatasetOperation extends Error {}

function assertCurrentDatasetOperation(operationId) {
  if (operationId !== datasetOperationId) throw new StaleDatasetOperation();
}

function beginDatasetOperation() {
  datasetOperationId += 1;
  chartRequestId += 1;
  clearDatasetOperationMessage();
  return datasetOperationId;
}

function clearDatasetOperationMessage() {
  $('dataset-operation-message')?.remove();
}

function showDatasetOperationMessage(message) {
  let status = $('dataset-operation-message');
  if (!status) {
    status = document.createElement('div');
    status.id = 'dataset-operation-message';
    status.className = 'recommendation';
    status.setAttribute('role', 'alert');
    document.querySelector('.content').prepend(status);
  }
  status.textContent = message;
  status.hidden = false;
}

function syncDatasetActions() {
  const deleteButton = $('delete-dataset');
  if (!deleteButton) return;
  deleteButton.hidden = !datasetId;
  deleteButton.disabled = deletionInProgress || !datasetId;
  deleteButton.textContent = deletionInProgress ? 'Deleting…' : 'Delete dataset';
  const exportButton = $('export-link');
  if (exportButton) exportButton.disabled = deletionInProgress || !datasetId;
}

function clearDatasetIfMatching(targetId, { operationId = null, invalidationOperationId = operationId,
  allowStoredId = false, message = 'This dataset is no longer available. Upload it again.' } = {}) {
  if (operationId !== null && operationId !== datasetOperationId) return false;
  const activeMatch = datasetId === targetId;
  let storedId = null, storageReadError = null;
  try { storedId = sessionStorage.getItem(DATASET_STORAGE_KEY); }
  catch (error) { storageReadError = error; }
  const storedMatch = storedId === targetId;
  const restoreMatch = allowStoredId && storedMatch;
  if (!activeMatch && !restoreMatch) return false;

  if (activeMatch) {
    datasetId = null;
    profileData = null;
    if (invalidationOperationId !== null && invalidationOperationId === datasetOperationId) datasetOperationId += 1;
    clearChart();
    setDatasetAvailable(false);
  }
  let storageError = storageReadError;
  if (storedMatch) {
    try { sessionStorage.removeItem(DATASET_STORAGE_KEY); }
    catch (error) { storageError = error; }
  }
  syncDatasetActions();
  showDatasetOperationMessage(storageError
    ? `${message} The saved reference could not be cleared: ${storageError.message}`
    : message);
  return true;
}

function responseErrorCode(response, detail) {
  const headerCode = response.headers.get('X-Error-Code');
  if (headerCode) return headerCode;
  // Older browsers may not expose the custom header through CORS; retain the
  // backend's established detail text as a compatibility fallback.
  return typeof detail === 'string' && detail.startsWith('Dataset not found')
    ? 'dataset_not_found' : null;
}

async function api(path, options, operationId = null, datasetContext = null) {
  let response;
  try { response = await fetch(`${API}${path}`, options); }
  finally { if (operationId !== null) assertCurrentDatasetOperation(operationId); }
  if (!response.ok) {
    let message = 'Request failed';
    let payload = null;
    try {
      try { payload = await response.json(); }
      finally { if (operationId !== null) assertCurrentDatasetOperation(operationId); }
      const detail = payload?.detail;
      message = typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : message;
    } catch (error) {
      if (error instanceof StaleDatasetOperation) throw error;
    }
    const error = new Error(message);
    error.code = responseErrorCode(response, payload?.detail);
    error.status = response.status;
    if (error.code === 'dataset_not_found' && datasetContext) {
      clearDatasetIfMatching(datasetContext.id, {
        operationId,
        invalidationOperationId: datasetContext.invalidationOperationId ?? operationId,
        allowStoredId: Boolean(datasetContext.allowStoredId),
        message: 'This dataset is no longer available. Upload it again.'
      });
    }
    throw error;
  }
  return response;
}

async function apiJson(path, options, operationId, datasetContext = null) {
  const response = await api(path, options, operationId, datasetContext);
  assertCurrentDatasetOperation(operationId);
  let result;
  try { result = await response.json(); }
  finally { assertCurrentDatasetOperation(operationId); }
  return result;
}

async function cleanupStaleUploadedDataset(staleId) {
  if (!staleId || staleId === datasetId) return;
  try {
    if (sessionStorage.getItem(DATASET_STORAGE_KEY) === staleId) return;
  } catch { return; }
  if (staleId === datasetId) return;
  try { await fetch(`${API}/dataset/${encodeURIComponent(staleId)}`, { method: 'DELETE' }); }
  catch { /* TTL cleanup remains the fallback; never surface cleanup failures. */ }
}

function deleteDataset() {
  const capturedId = datasetId;
  if (!capturedId || deletionInProgress) return;
  $('delete-dataset-name').textContent = $('dataset-name').textContent;
  $('delete-modal-status').textContent = '';
  $('delete-dataset-modal').showModal();
}

async function confirmDeleteDataset() {
  const capturedId = datasetId;
  if (!capturedId || deletionInProgress) return;
  const modal = $('delete-dataset-modal');
  const cancelButton = modal.querySelector('.modal-cancel');
  const confirmButton = modal.querySelector('.modal-delete');
  const status = $('delete-modal-status');
  const deleteOperationId = beginDatasetOperation();
  deletionInProgress = true;
  cancelButton.disabled = true;
  confirmButton.disabled = true;
  status.textContent = 'Deleting dataset…';
  syncDatasetActions();
  let shouldClose = false;
  try {
    await api(`/dataset/${encodeURIComponent(capturedId)}`, { method: 'DELETE' }, null,
      { id: capturedId, invalidationOperationId: deleteOperationId });
    clearDatasetIfMatching(capturedId, {
      invalidationOperationId: deleteOperationId,
      message: 'Dataset deleted. Upload another dataset to continue.'
    });
    shouldClose = true;
  } catch (error) {
    if (error.code === 'dataset_not_found') {
      clearDatasetIfMatching(capturedId, {
        invalidationOperationId: deleteOperationId,
        message: 'This dataset is no longer available. Upload it again.'
      });
      shouldClose = true;
    } else if (datasetId === capturedId && datasetOperationId === deleteOperationId) {
      status.textContent = `Could not delete the dataset: ${error.message}. You can retry.`;
      showDatasetOperationMessage(`Could not delete the dataset: ${error.message}. You can retry.`);
    }
  } finally {
    deletionInProgress = false;
    syncDatasetActions();
    cancelButton.disabled = false;
    confirmButton.disabled = false;
    if (shouldClose && modal.open) modal.close();
  }
}

async function exportDataset(event) {
  event.preventDefault();
  const capturedId = datasetId;
  const operationId = datasetOperationId;
  if (!capturedId || deletionInProgress) return;
  const button = $('export-link');
  button.disabled = true;
  try {
    const response = await api(`/dataset/${encodeURIComponent(capturedId)}/export`, undefined, operationId, { id: capturedId });
    assertCurrentDatasetOperation(operationId);
    let blob;
    try { blob = await response.blob(); }
    finally { assertCurrentDatasetOperation(operationId); }
    if (datasetId !== capturedId) return;
    const disposition = response.headers.get('Content-Disposition') || '';
    const filenameMatch = disposition.match(/filename\*?=(?:UTF-8''|\")?([^;\"]+)/i);
    const filename = filenameMatch ? decodeURIComponent(filenameMatch[1].replace(/\"/g, '').trim()) : 'datapilot-report.json';
    const objectUrl = URL.createObjectURL(blob);
    const downloadLink = document.createElement('a');
    downloadLink.href = objectUrl;
    downloadLink.download = filename;
    document.body.append(downloadLink);
    downloadLink.click();
    downloadLink.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 0);
  } catch (error) {
    if (error instanceof StaleDatasetOperation || operationId !== datasetOperationId) return;
    if (error.code !== 'dataset_not_found' && datasetId === capturedId) {
      showDatasetOperationMessage(`Could not export the report: ${error.message}`);
    }
  } finally {
    if (datasetId === capturedId) syncDatasetActions();
  }
}

async function upload(file) {
  $('upload-message').textContent = 'Uploading and profiling your dataset…';
  if (!/\.(csv|xlsx|xls)$/i.test(file.name)) {
    $('upload-message').textContent = 'Choose a CSV, XLSX, or XLS file.'; return;
  }
  if (file.size > 20 * 1024 * 1024) {
    $('upload-message').textContent = 'This file is larger than the 20 MB limit.'; return;
  }
  const operationId = beginDatasetOperation();
  try {
    const body = new FormData(); body.append('file', file);
    const response = await api('/upload', { method: 'POST', body });
    const result = await response.json();
    if (operationId !== datasetOperationId) {
      await cleanupStaleUploadedDataset(result.dataset_id);
      return;
    }
    assertCurrentDatasetOperation(operationId);
    await loadDataset(result.dataset_id, file.name, result.profile, operationId, true, false, result);
    assertCurrentDatasetOperation(operationId);
  } catch (error) {
    if (error instanceof StaleDatasetOperation || operationId !== datasetOperationId) return;
    const message = `Upload failed: ${error.message}`;
    $('upload-message').textContent = message;
    showDatasetOperationMessage(message);
  }
}

async function loadDataset(nextDatasetId, filename, nextProfileData, operationId, navigateToOverview = true, allowStoredId = false, sheetMetadata = null) {
  let staged;
  try {
    staged = await Promise.all([
      apiJson(`/dataset/${nextDatasetId}/preview`, undefined, operationId, { id: nextDatasetId, allowStoredId }),
      apiJson(`/dataset/${nextDatasetId}/quality`, undefined, operationId, { id: nextDatasetId, allowStoredId }),
      apiJson(`/dataset/${nextDatasetId}/eda`, undefined, operationId, { id: nextDatasetId, allowStoredId })
    ]);
  } finally { assertCurrentDatasetOperation(operationId); }
  const [preview, quality, eda] = staged;
  let persistenceError = null;
  try { sessionStorage.setItem(DATASET_STORAGE_KEY, nextDatasetId); }
  catch (error) { persistenceError = error; }
  assertCurrentDatasetOperation(operationId);
  datasetId = nextDatasetId;
  profileData = nextProfileData;
  worksheetNames = sheetMetadata?.sheet_names || nextProfileData.sheet_names || [];
  selectedWorksheet = sheetMetadata?.selected_sheet || nextProfileData.selected_sheet || null;
  const worksheetPicker = $('worksheet-picker');
  worksheetPicker.hidden = !worksheetNames.length;
  $('worksheet-select').innerHTML = worksheetNames.map(name => `<option value="${esc(name)}">${esc(name)}</option>`).join('');
  $('worksheet-select').value = selectedWorksheet || worksheetNames[0] || '';
  $('worksheet-select').disabled = false;
  $('worksheet-status').textContent = selectedWorksheet ? `Analyzing ${selectedWorksheet}` : '';
  clearChart();
  if (chartMessageElement) chartMessageElement.textContent = '';
  $('upload-message').textContent = 'Dataset ready.';
  $('dataset-name').textContent = filename;
  $('dataset-subtitle').textContent = `${profileData.rows.toLocaleString()} rows · ${profileData.columns} columns`;
  const items = [
    ['Rows', profileData.rows.toLocaleString(), 'Records in this dataset', '▤'],
    ['Columns', profileData.columns, 'Fields available', '▥'],
    ['Missing values', profileData.missing_values.toLocaleString(), profileData.missing_values ? 'Review data quality' : 'No missing values detected', '◌'],
    ['Duplicate rows', profileData.duplicate_rows.toLocaleString(), profileData.duplicate_rows ? 'May need review' : 'No duplicates detected', '⧉'],
    ['Numerical', profileData.numerical_columns.length, 'Numeric fields', '∑'],
    ['Categorical', profileData.categorical_columns.length, 'Category fields', '▤'],
    ['Identifiers', (profileData.identifier_columns || []).length, 'Keys and codes', '⌗'],
    ['Date fields', profileData.date_columns.length, 'Date-like fields', '◷'],
    ['Memory', formatBytes(profileData.memory_bytes), 'Approximate in-memory size', '⌁']
  ];
  $('kpis').innerHTML = items.map(item => `<div class="kpi"><span class="kpi-icon">${item[3]}</span><div class="kpi-label">${item[0]}</div><div class="kpi-value">${item[1]}</div><div class="kpi-note">${item[2]}</div></div>`).join('');
  const columnGroups = [
    ['Numerical columns', profileData.numerical_columns || []],
    ['Categorical columns', profileData.categorical_columns || []],
    ['Date fields', profileData.date_columns || []],
    ['Identifiers', profileData.identifier_columns || []]
  ];
  $('column-summary').innerHTML = columnGroups.map(([label, columns]) => `<div><b>${label}</b><span>${columns.length ? columns.map(esc).join(', ') : 'None detected'}</span></div>`).join('');
  renderPreview(preview); renderQuality(quality); renderEda(eda); initColumns();
  setDatasetAvailable(true); renderDashboardSnapshot(); syncDatasetActions();
  if (navigateToOverview) location.hash = 'overview';
  if (persistenceError) {
    const message = `Dataset ready, but it could not be saved for this session: ${persistenceError.message}`;
    $('upload-message').textContent = message;
    showDatasetOperationMessage(message);
  }
}

async function switchWorksheet() {
  const requestedSheet = $('worksheet-select').value;
  const capturedId = datasetId;
  if (!capturedId || !requestedSheet || requestedSheet === selectedWorksheet) return;
  const operationId = beginDatasetOperation();
  $('worksheet-select').disabled = true;
  $('worksheet-status').textContent = `Switching to ${requestedSheet}…`;
  clearChart();
  setDatasetAvailable(false);
  try {
    const result = await apiJson(`/dataset/${encodeURIComponent(capturedId)}/worksheet`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sheet_name: requestedSheet })
    }, operationId, { id: capturedId });
    assertCurrentDatasetOperation(operationId);
    await loadDataset(capturedId, result.filename, result.profile, operationId, false, false, result);
    assertCurrentDatasetOperation(operationId);
    $('worksheet-status').textContent = `Now analyzing ${requestedSheet}`;
  } catch (error) {
    if (error instanceof StaleDatasetOperation || operationId !== datasetOperationId) return;
    $('worksheet-status').textContent = `Could not switch worksheets: ${error.message}`;
    try {
      const active = await apiJson(`/dataset/${encodeURIComponent(capturedId)}/profile`, undefined,
        operationId, { id: capturedId });
      await loadDataset(capturedId, active.filename, active, operationId, false, false, active);
    } catch (restoreError) {
      if (!(restoreError instanceof StaleDatasetOperation) && operationId === datasetOperationId) {
        showDatasetOperationMessage(`Could not reload the active worksheet: ${restoreError.message}`);
      }
    }
  } finally {
    if (operationId === datasetOperationId && datasetId === capturedId) $('worksheet-select').disabled = false;
  }
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1048576).toFixed(1)} MB`;
}

function renderPreview(data) {
  $('preview-table').innerHTML = `<table class="table table-hover"><thead><tr>${data.columns.map(column => `<th>${esc(column.name)}<small class="d-block fw-normal">${esc(column.dtype)}</small></th>`).join('')}</tr></thead><tbody>${data.rows.map(row => `<tr>${row.map(value => `<td title="${esc(value)}">${esc(value === null ? '—' : value)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

function renderQuality(data) {
  $('quality-table').innerHTML = data.columns.length ? data.columns.map(column => `<div class="quality-row"><b>${esc(column.column)}</b><span>${column.missing} missing · ${column.missing_percent}%</span><span class="quality-tag ${column.missing || column.constant || column.suspicious_type ? 'warn' : ''}">${column.suspicious_type ? 'Check type' : column.constant ? 'Constant' : column.missing ? 'Review' : 'Looks good'}</span></div>`).join('') : '<div class="recommendation">No columns to inspect.</div>';
  $('recommendations').innerHTML = data.recommendations.length
    ? '<div class="section-kicker mt-3">SUGGESTIONS</div>' + data.recommendations.slice(0, 8).map(item => `<div class="recommendation"><b>${esc(item.title)}</b>${esc(item.detail)}</div>`).join('')
    : '<div class="recommendation">No cleaning suggestions for this dataset.</div>';
}

function renderEda(data) {
  const blocks = [];
  for (const [column, stats] of Object.entries(data.numerical)) {
    blocks.push(`<div class="eda-block"><div class="eda-title">${esc(column)} <span class="text-muted fw-normal">· numerical</span></div><div class="stat-chips">${Object.entries(stats).map(([key, value]) => `<span class="stat-chip">${key}: <b>${esc(typeof value === 'number' ? Number(value).toLocaleString(undefined, { maximumFractionDigits: 3 }) : value)}</b></span>`).join('')}</div></div>`);
  }
  for (const [column, stats] of Object.entries(data.categorical)) {
    blocks.push(`<div class="eda-block"><div class="eda-title">${esc(column)} <span class="text-muted fw-normal">· ${stats.unique} unique</span></div><div class="stat-chips">${stats.frequencies.slice(0, 5).map(item => `<span class="stat-chip">${esc(item.value)}: <b>${item.count}</b></span>`).join('')}</div></div>`);
  }
  for (const [column, stats] of Object.entries(data.dates)) {
    blocks.push(`<div class="eda-block"><div class="eda-title">${esc(column)} <span class="text-muted fw-normal">· date</span></div><div class="stat-chips"><span class="stat-chip">From ${esc(stats.earliest)}</span><span class="stat-chip">To ${esc(stats.latest)}</span><span class="stat-chip">${stats.range_days} days</span></div></div>`);
  }
  $('eda-content').innerHTML = blocks.length ? blocks.join('') : '<div class="recommendation">No statistics available for this dataset yet.</div>';
}

function initColumns() {
  updateChartControls();
}

function assignFieldToNextRole(field) {
  for (const id of ['x-column', 'y-column', 'group-by']) {
    const select = $(id);
    if (!select.hidden && !select.disabled && Array.from(select.options).some(option => option.value === field)) {
      select.value = field;
      onChartSelectionChange();
      return;
    }
  }
}

function renderFieldList(types) {
  const groups = [['Numerical', 'numerical'], ['Categorical', 'categorical'], ['Identifiers', 'identifier'], ['Dates', 'date']];
  $('field-list').innerHTML = groups.map(([label, type]) => {
    const fields = Object.keys(types).filter(name => types[name] === type);
    if (!fields.length) return '';
    return '<div class="field-group"><h5>' + label + '</h5>' + fields.map(name => '<button type="button" class="field-chip" draggable="true" data-field="' + esc(name) + '"><span aria-hidden="true">::</span>' + esc(name) + '</button>').join('') + '</div>';
  }).join('') || '<p class="field-empty">No fields are available.</p>';
}

function updateChartControls() {
  const type = $('chart-type').value;
  const types = profileData?.column_types || {};
  const numerical = Object.keys(types).filter(name => types[name] === 'numerical');
  const categorical = Object.keys(types).filter(name => types[name] === 'categorical' || types[name] === 'identifier');
  const dates = Object.keys(types).filter(name => types[name] === 'date');
  const heatmap = $('heatmap-columns');
  const xOptions = ['histogram','box','scatter'].includes(type) ? numerical : type === 'line' ? dates : ['bar','pie'].includes(type) ? categorical : [];
  const yOptions = ['scatter','line'].includes(type) ? numerical : ['bar','pie'].includes(type) ? numerical : [];
  const optionalY = ['bar','pie'].includes(type);
  renderFieldList(types);
  const fillSelect = (select, values, label, optional = false, role = '') => {
    const previous = select.value;
    const placeholder = optional ? 'No measure (count rows)' : 'Select ' + label.toLowerCase();
    select.innerHTML = '<option value="">' + placeholder + '</option>' + values.map(name => '<option value="' + esc(name) + '">' + esc(name) + ' - ' + types[name] + '</option>').join('');
    select.setAttribute('aria-label', label);
    if (values.includes(previous)) select.value = previous;
    else if (!optional && values.length) select.value = values[0];
    select.hidden = role === 'y' && !values.length && !optional;
    select.disabled = (!values.length && !optional) || type === 'heatmap';
  };
  const xSelect = $('x-column'), ySelect = $('y-column');
  fillSelect(xSelect, xOptions, 'X field');
  fillSelect(ySelect, yOptions, 'Y measure', optionalY, 'y');
  const groupOptions = ['heatmap','pie'].includes(type) ? [] : categorical.filter(name => name !== xSelect.value);
  fillSelect($('group-by'), groupOptions, 'Group field', true);
  $('x-control').hidden = type === 'heatmap';
  $('y-control').hidden = type === 'heatmap' || (!yOptions.length && !optionalY);
  heatmap.hidden = type !== 'heatmap';
  $('aggregation-control').hidden = !['bar','pie'].includes(type);
  $('group-control').hidden = !groupOptions.length;
  if (type === 'heatmap') {
    const selected = new Set(Array.from(heatmap.selectedOptions, option => option.value));
    heatmap.innerHTML = numerical.map(name => '<option value="' + esc(name) + '">' + esc(name) + ' - numerical</option>').join('');
    Array.from(heatmap.options).forEach(option => { option.selected = selected.size ? selected.has(option.value) : numerical.length > 1; });
    heatmap.setAttribute('aria-label', 'Numerical columns for correlation heatmap (select at least two)');
    heatmap.disabled = numerical.length < 2;
    heatmap.size = Math.min(Math.max(numerical.length, 2), 5);
  }
  const availability = {
    histogram: [numerical.length > 0, 'No numerical measurement is available for a histogram. Identifiers are excluded.'],
    box: [numerical.length > 0, 'No numerical measurement is available for a box plot. Identifiers are excluded.'],
    bar: [categorical.length > 0, 'No categorical or identifier field is available for a bar chart.'],
    scatter: [numerical.length > 1, 'A scatter plot needs two numerical measurement fields.'],
    line: [dates.length > 0 && numerical.length > 0, 'A line chart needs a date/time X field and a numerical Y field.'],
    pie: [categorical.length > 0, 'A pie chart needs a categorical or identifier field.'],
    heatmap: [numerical.length > 1, 'A correlation heatmap needs at least two numerical measurement fields.']
  }[type];
  const heatmapValid = type !== 'heatmap' || heatmap.selectedOptions.length >= 2;
  const aggregation = $('aggregation').value;
  const measureValid = !['bar', 'pie'].includes(type) || aggregation === 'count' || Boolean(ySelect.value && numerical.includes(ySelect.value));
  $('draw-chart').disabled = !availability[0] || !heatmapValid || !measureValid;
  if (chartMessageElement) {
    chartMessageElement.classList.remove('error');
    chartMessageElement.textContent = !availability[0] ? availability[1]
      : !heatmapValid ? 'Select at least two numerical fields for the heatmap.'
        : !measureValid ? 'Choose a numerical Y measure for this aggregation.' : '';
  }
}
function clearChart() {
  chartRequestId += 1;
  if (window.Plotly && $('chart').data) Plotly.purge('chart');
  else $('chart').replaceChildren();
}
function onChartSelectionChange() {
  clearChart(); updateChartControls();
  if (! $('draw-chart').disabled && chartMessageElement) chartMessageElement.textContent = 'Generate the chart to view the selected fields.';
}
$('chart-type').addEventListener('change', onChartSelectionChange);
$('x-column').addEventListener('change', onChartSelectionChange);
$('y-column').addEventListener('change', onChartSelectionChange);
$('group-by').addEventListener('change', onChartSelectionChange);
$('aggregation').addEventListener('change', onChartSelectionChange);
$('heatmap-columns').addEventListener('change', onChartSelectionChange);
$('field-list').addEventListener('click', event => {
  const field = event.target.closest('[data-field]')?.dataset.field;
  if (field) assignFieldToNextRole(field);
});
$('field-list').addEventListener('dragstart', event => {
  const field = event.target.closest('[data-field]')?.dataset.field;
  if (field) event.dataTransfer.setData('text/plain', field);
});
document.querySelectorAll('.field-drop-target').forEach(target => {
  target.addEventListener('dragover', event => event.preventDefault());
  target.addEventListener('drop', event => {
    event.preventDefault();
    const select = $(target.dataset.target);
    const field = event.dataTransfer.getData('text/plain');
    if (Array.from(select.options).some(option => option.value === field)) {
      select.value = field;
      onChartSelectionChange();
    }
  });
});
$('draw-chart').addEventListener('click', async () => {
  if (!datasetId) return;
  const type = $('chart-type').value;
  const x = $('x-column').value, y = $('y-column').value;
  const groupBy = $('group-by').value;
  const selectedHeatmapColumns = Array.from($('heatmap-columns').selectedOptions, option => option.value);
  if (type !== 'heatmap' && !x) { chartMessageElement.textContent = 'Choose a compatible X column to generate this chart.'; return; }
  if (['scatter', 'line'].includes(type) && !y) { chartMessageElement.textContent = 'Choose a compatible Y column to generate this chart.'; return; }
  if (['bar', 'pie'].includes(type) && y && $('aggregation').value !== 'count' && !profileData?.numerical_columns?.includes(y)) {
    chartMessageElement.textContent = 'Choose a numerical field for SUM, AVERAGE, MIN, or MAX.'; return;
  }
  const params = new URLSearchParams({ chart_type: type, aggregation: $('aggregation').value });
  if (type !== 'heatmap') params.set('x', x);
  if (type === 'heatmap') params.set('columns', JSON.stringify(selectedHeatmapColumns));
  if (['scatter', 'line', 'bar', 'pie'].includes(type) && y) params.set('y', y);
  if (type === 'box' && groupBy) params.set('group_by', groupBy);
  if (!['box', 'pie', 'heatmap'].includes(type) && groupBy) params.set('group_by', groupBy);
  let requestId;
  try {
    chartMessageElement.classList.remove('error');
    chartMessageElement.textContent = 'Preparing chart…';
    clearChart();
    requestId = ++chartRequestId;
    const chartDatasetId = datasetId;
    const operationId = datasetOperationId;
    const result = await api(`/dataset/${encodeURIComponent(chartDatasetId)}/chart?${params}`, undefined,
      operationId, { id: chartDatasetId }).then(response => response.json());
    if (requestId !== chartRequestId) return;
    await new Promise(requestAnimationFrame);
    if (requestId !== chartRequestId) return;
    const xAxis = result.layout.xaxis || {}, yAxis = result.layout.yaxis || {};
    const render = chartRenderQueue.then(async () => {
      if (requestId !== chartRequestId) return false;
      await Plotly.newPlot('chart', result.data, {
      ...result.layout, autosize: true, height: 390, paper_bgcolor: '#fff', plot_bgcolor: '#fff',
      font: { family: 'DM Sans', color: '#6d7890', size: 11 },
      title: { text: result.layout.title?.text || result.layout.title || 'Data visualization', x: 0.02, xanchor: 'left', y: 0.98, yanchor: 'top', pad: { b: 16 } },
      ...(type === 'pie' ? {} : {
        xaxis: { ...xAxis, automargin: true, title: { text: typeof xAxis.title === 'string' ? xAxis.title : xAxis.title?.text || 'X', standoff: 14 } },
        yaxis: { ...yAxis, automargin: true, title: { text: typeof yAxis.title === 'string' ? yAxis.title : yAxis.title?.text || 'Y', standoff: 14 } }
      }),
      margin: { l: 68, r: 32, t: 78, b: 82 }
      }, { responsive: true, displayModeBar: false, scrollZoom: true });
      if (requestId !== chartRequestId) {
        Plotly.purge('chart');
        return false;
      }
      return true;
    });
    chartRenderQueue = render.catch(() => {});
    if (!await render || requestId !== chartRequestId) return;
    chartMessageElement.textContent = '';
    resizeChart();
  } catch (error) {
    if (requestId !== chartRequestId) return;
    clearChart(); chartMessageElement.classList.add('error'); chartMessageElement.textContent = error.message;
  }
});

function resizeChart() {
  const chart = $('chart');
  if (!window.Plotly || !chart.data || chart.closest('.page-view')?.hidden) return;
  requestAnimationFrame(() => Plotly.Plots.resize(chart));
}

let resizeTimer;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer); resizeTimer = setTimeout(resizeChart, 120);
});

const routeInfo = {
  dashboard: ['Dashboard', 'Your workspace at a glance.'],
  upload: ['Upload dataset', 'Bring a CSV or Excel file into your workspace.'],
  overview: ['Data overview', 'Review the dataset profile, key metrics, and a sample of your rows.'],
  quality: ['Data quality', 'Review missing values, duplicates, and suggested checks.'],
  eda: ['Exploratory analysis', 'Explore descriptive statistics and category frequencies.'],
  visualizations: ['Visualizations', 'Build interactive charts from your dataset.'],
  about: ['About DataPilot AI', 'A local analytics workspace for understanding your data.']
};

function makePage(route, includeHeading = true) {
  const [title, description] = routeInfo[route];
  const page = document.createElement('section');
  page.className = 'page-view'; page.id = `page-${route}`; page.hidden = true;
  if (includeHeading) page.innerHTML = `<div class="route-heading"><div class="section-kicker">DATAPILOT AI</div><h2>${title}</h2><p>${description}</p></div>`;
  return page;
}

function emptyState(title, description) {
  const box = document.createElement('div'); box.className = 'panel route-empty';
  box.innerHTML = `<div class="panel-heading"><div><h3>${title}</h3><p>${description}</p></div><span class="panel-icon blue">↑</span></div><a class="primary-button route-upload-link" href="#upload">Upload a dataset <span>↗</span></a>`;
  return box;
}

function initSpa() {
  const content = document.querySelector('.content');
  const welcome = document.querySelector('.welcome'), uploadCard = document.querySelector('.upload-card');
  uploadElement = uploadCard;
  const results = $('results'), datasetHeading = results.querySelector('.dataset-heading');
  const actionGroup = document.createElement('div'); actionGroup.className = 'dataset-actions';
  actionGroup.style.cssText = 'display:flex;align-items:center;gap:8px;flex-wrap:wrap';
  const exportButton = document.createElement('button');
  exportButton.id = 'export-link'; exportButton.type = 'button'; exportButton.className = 'outline-button';
  exportButton.style.cssText = 'font-family:inherit;cursor:pointer';
  exportButton.innerHTML = '↓ <span>Export report</span>';
  const deleteButton = document.createElement('button');
  deleteButton.id = 'delete-dataset'; deleteButton.type = 'button';
  deleteButton.className = 'outline-button delete-button'; deleteButton.textContent = 'Delete dataset';
  deleteButton.style.cssText = 'font-family:inherit;color:#b95656;border-color:#f0d7d7;cursor:pointer';
  deleteButton.hidden = true;
  $('export-link').replaceWith(actionGroup);
  actionGroup.append(exportButton, deleteButton);
  deleteButton.addEventListener('click', deleteDataset);
  exportButton.addEventListener('click', exportDataset);
  const deleteModal = document.createElement('dialog');
  deleteModal.id = 'delete-dataset-modal';
  deleteModal.className = 'delete-modal';
  deleteModal.setAttribute('aria-labelledby', 'delete-modal-title');
  deleteModal.innerHTML = '<div class="delete-modal-icon" aria-hidden="true">!</div><h2 id="delete-modal-title">Delete this dataset?</h2><p>Delete <strong id="delete-dataset-name"></strong>? This action cannot be undone.</p><p id="delete-modal-status" class="delete-modal-status" role="status" aria-live="polite"></p><div class="delete-modal-actions"><button type="button" class="modal-cancel">Cancel</button><button type="button" class="modal-delete">Delete dataset</button></div>';
  document.body.append(deleteModal);
  deleteModal.querySelector('.modal-cancel').addEventListener('click', () => deleteModal.close());
  deleteModal.querySelector('.modal-delete').addEventListener('click', confirmDeleteDataset);
  deleteModal.addEventListener('cancel', event => { if (deletionInProgress) event.preventDefault(); });
  $('worksheet-select').addEventListener('change', switchWorksheet);
  const preview = results.querySelector('.preview-panel'), footer = $('about');
  const qualityPanel = $('quality'), edaPanel = $('analysis'), visualPanel = $('visuals');
  chartMessageElement = $('chart-message');
  // Remove legacy in-page fragment targets so route hashes never scroll into hidden content.
  welcome.removeAttribute('id'); uploadCard.id = 'upload-card'; qualityPanel.id = 'quality-panel';
  edaPanel.id = 'eda-panel'; visualPanel.id = 'visualizations-panel'; footer.removeAttribute('id');
  const pages = {};
  for (const route of Object.keys(routeInfo)) pages[route] = makePage(route, route !== 'dashboard');

  const dashboardUploadSlot = document.createElement('div'); dashboardUploadSlot.id = 'dashboard-upload-slot';
  const uploadSlot = document.createElement('div'); uploadSlot.id = 'upload-slot';
  pages.dashboard.append(welcome, dashboardUploadSlot);
  pages.upload.append(uploadSlot);

  const snapshot = document.createElement('div'); snapshot.className = 'panel dashboard-snapshot'; snapshot.id = 'dashboard-snapshot';
  snapshot.innerHTML = '<div class="panel-heading"><div><h3>Workspace snapshot</h3><p id="dashboard-snapshot-note">Upload a dataset to see its key metrics here.</p></div></div><div class="snapshot-values" id="dashboard-snapshot-values"></div>';
  pages.dashboard.append(snapshot);

  const overviewData = document.createElement('div'); overviewData.className = 'dataset-content';
  const columnPanel = document.createElement('div'); columnPanel.className = 'panel column-panel';
  columnPanel.innerHTML = '<div class="panel-heading"><div><h3>Column types</h3><p>Fields available for analysis</p></div></div><div id="column-summary" class="column-summary"></div>';
  overviewData.append(datasetHeading, $('kpis'), columnPanel, preview);
  pages.overview.append(emptyState('No dataset loaded yet', 'Upload a dataset to see its profile, summary metrics, and preview.'), overviewData);

  for (const [route, panel, title, description] of [
    ['quality', qualityPanel, 'No quality report yet', 'Upload a dataset to see missing values, duplicates, and recommendations.'],
    ['eda', edaPanel, 'No analysis to show yet', 'Upload a dataset to calculate descriptive statistics and category frequencies.'],
    ['visualizations', visualPanel, 'No dataset to visualize yet', 'Upload a dataset to choose columns and generate interactive charts.']
  ]) {
    const data = document.createElement('div'); data.className = 'dataset-content'; data.append(panel);
    pages[route].append(emptyState(title, description), data);
  }

  const aboutPanel = document.createElement('div'); aboutPanel.className = 'about-page';
  aboutPanel.innerHTML = `<section class="panel about-intro"><div class="panel-heading"><div><div class="section-kicker">ABOUT THE PRODUCT</div><h3>Upload your data. Discover insights.</h3><p>DataPilot AI is an AI-powered data analytics platform designed to help users understand, explore, and gain insights from their datasets.</p></div><span class="panel-icon purple">✦</span></div></section>
    <div class="about-grid">
      <section class="panel about-section"><h3>Key features</h3><ul><li>Automated Data Profiling</li><li>Data Quality Assessment</li><li>Exploratory Data Analysis</li><li>Interactive Data Visualization</li><li>AI-Powered Data Insights <span class="planned-tag">Planned</span></li></ul></section>
      <section class="panel about-section"><h3>Technology stack</h3><div class="technology-tags"><span>Python</span><span>FastAPI</span><span>Pandas</span><span>NumPy</span><span>Plotly.js</span><span>HTML</span><span>CSS</span><span>Bootstrap</span><span>JavaScript</span></div></section>
      <section class="panel about-section"><h3>Product information</h3><dl><div><dt>Product name</dt><dd>DataPilot AI</dd></div><div><dt>Category</dt><dd>Data Analytics SaaS</dd></div><div><dt>Version</dt><dd>Stage 1 / MVP</dd></div><div><dt>Development status</dt><dd>Local Development</dd></div></dl></section>
      <section class="panel about-section privacy-note"><h3>Privacy and data handling</h3><p>Uploaded datasets are processed in server memory for this local development session. Data is cleared when the backend restarts; files are not permanently stored by this application.</p></section>
    </div>`;
  pages.about.append(aboutPanel, footer);

  results.remove(); uploadCard.remove();
  Object.values(pages).forEach(page => content.append(page));
  setDatasetAvailable(false);
  syncDatasetActions();
  if (!routeInfo[location.hash.slice(1)]) history.replaceState(null, '', `${location.pathname}${location.search}#dashboard`);
  renderRoute();
}

function setDatasetAvailable(available) {
  document.querySelectorAll('.dataset-content').forEach(element => { element.hidden = !available; });
  document.querySelectorAll('.route-empty').forEach(element => { element.hidden = available; });
}

function renderDashboardSnapshot() {
  if (!profileData) return;
  const values = [
    ['Rows', profileData.rows.toLocaleString()], ['Columns', profileData.columns],
    ['Missing', profileData.missing_values.toLocaleString()], ['Duplicates', profileData.duplicate_rows.toLocaleString()]
  ];
  $('dashboard-snapshot-note').textContent = `${$('dataset-name').textContent} is ready to explore.`;
  $('dashboard-snapshot-values').innerHTML = values.map(([label, value]) => `<div><span>${label}</span><b>${value}</b></div>`).join('');
}

function renderRoute() {
  const route = routeInfo[location.hash.slice(1)] ? location.hash.slice(1) : 'dashboard';
  document.querySelectorAll('.page-view').forEach(page => { page.hidden = page.id !== `page-${route}`; });
  document.querySelectorAll('.sidebar .nav-item').forEach(link => {
    const active = link.getAttribute('href') === `#${route}`;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current');
  });
  document.querySelector('.crumb b').textContent = routeInfo[route][0];
  const slot = route === 'upload' ? 'upload-slot' : 'dashboard-upload-slot';
  $(slot).append(uploadElement);
  window.scrollTo({ top: 0, behavior: 'auto' });
  if (route === 'visualizations') setTimeout(resizeChart, 40);
}

async function restoreDataset() {
  const operationId = beginDatasetOperation();
  let storedId;
  try { storedId = sessionStorage.getItem(DATASET_STORAGE_KEY); }
  catch (error) {
    if (operationId === datasetOperationId) {
      const message = `Could not check for a saved dataset: ${error.message}`;
      $('upload-message').textContent = message;
      showDatasetOperationMessage(message);
    }
    return;
  }
  if (!storedId) return;
  try {
    const result = await apiJson(`/dataset/${encodeURIComponent(storedId)}/profile`, undefined, operationId,
      { id: storedId, allowStoredId: true });
    assertCurrentDatasetOperation(operationId);
    await loadDataset(storedId, result.filename, result, operationId, false, true, result);
    assertCurrentDatasetOperation(operationId);
  } catch (error) {
    if (error instanceof StaleDatasetOperation || operationId !== datasetOperationId) return;
    if (error.code === 'dataset_not_found') return;
    const message = `Could not restore the saved dataset: ${error.message}`;
    $('upload-message').textContent = message;
    showDatasetOperationMessage(message);
  }
}

window.addEventListener('hashchange', renderRoute);
initSpa();
restoreDataset();
