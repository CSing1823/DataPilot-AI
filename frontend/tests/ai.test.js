// Run from the project root: node --test frontend/tests/ai.test.js
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const shared = require('../js/shared.js');

Object.assign(globalThis, shared);  // Browsers share these through plain script tags.
const ai = require('../js/ai.js');

const done = (question, answer) => ({ question, answer, status: 'done' });

test('answer text is escaped and only simple formatting is added back', () => {
  assert.equal(ai.formatAiText('**Laptop** sold `2,200`\nthis year\n\nDone'),
    '<p><strong>Laptop</strong> sold <code>2,200</code><br>this year</p><p>Done</p>');
  assert.equal(ai.formatAiText('Top:\n- a\n* **b**\n\n3. c\n4. d'),
    '<p>Top:</p><ul><li>a</li><li><strong>b</strong></li></ul><ol start="3"><li>c</li><li>d</li></ol>');
  assert.equal(ai.formatAiText('1.5 million and 2 * 3 * 4'), '<p>1.5 million and 2 * 3 * 4</p>');
  assert.equal(ai.formatAiText('**`a**b`** and `**x`'),
    '<p><strong><code>a&#42;&#42;b</code></strong> and <code>&#42;&#42;x</code></p>');
});

test('HTML, links and images in answers stay inert text', () => {
  const attacks = ['<img src=x onerror=alert(1)>', '<script>alert(1)</script>', '`<b>x</b>`', '**<a href="javascript:x">y</a>**',
    '- <svg onload=alert(1)>', '1. <iframe src=x>', '[click](javascript:alert(1))', '![x](https://evil.example/a.png)', '" onmouseover="x'];
  for (const attack of attacks) {
    const html = ai.formatAiText(attack);
    const tags = html.match(/<[^>]*>/g) || [];
    assert.ok(tags.every(tag => /^<\/?(p|br|ul|ol|li|strong|code)>$/.test(tag)), html);
  }
});

const tableStart = '<div class="table-wrap" tabindex="0" role="region" aria-label="Table"><table class="table">';

test('simple pipe tables are rendered', () => {
  assert.equal(ai.formatAiText('Top:\n| Product | Sales |\n|:---|---:|\n| **Phone** | `2,110` |\n| A \\| B | 5 |\nDone'),
    `<p>Top:</p>${tableStart}<thead><tr><th>Product</th><th>Sales</th></tr></thead><tbody>` +
    '<tr><td><strong>Phone</strong></td><td><code>2,110</code></td></tr><tr><td>A | B</td><td>5</td></tr></tbody></table></div><p>Done</p>');
  assert.ok(ai.formatAiText('a | b\n--- | ---\n1 | 2').includes('<tr><td>1</td><td>2</td></tr>'));  // No outer pipes.
  assert.ok(ai.formatAiText('| a | b |\n|---|---|\n| | 2 |').includes('<tr><td></td><td>2</td></tr>'));  // Empty cell.
});

test('malformed tables stay plain text', () => {
  assert.equal(ai.formatAiText('| a | b |\n|---|---|\n| 1 | 2 | 3 |'), '<p>| a | b |<br>|---|---|<br>| 1 | 2 | 3 |</p>');
  for (const text of ['| a | b |\n|---|', '| a | b |\n| 1 | 2 |', '| a | b |', '|---|---|\n| 1 | 2 |', 'a | b\n| x | --- |']) {
    const html = ai.formatAiText(text);
    assert.ok(!html.includes('<table'), html);
    assert.equal(html.replace(/<\/?p>/g, '').replaceAll('<br>', '\n'), text);
  }
});

test('HTML and scripts inside table cells and headings stay inert', () => {
  const html = ai.formatAiText('# <script>alert(0)</script>\n| <img src=x onerror=alert(1)> | b |\n|---|---|\n| <script>alert(2)</script> | </td></table><a href="javascript:x">y</a> |');
  const tags = html.replace(tableStart, '<table>').match(/<[^>]*>/g);
  assert.ok(tags.every(tag => /^<\/?(p|strong|div|table|thead|tbody|tr|th|td)>$/.test(tag)), html);
  assert.equal(html.match(/<td>/g).length, 2);
  assert.ok(html.includes('&lt;script&gt;alert(2)&lt;/script&gt;'));
});

test('headings become bold text', () => {
  assert.equal(ai.formatAiText('## Top products ##\n- a\n### **Next**\ntext\n#1 seller'),
    '<p><strong>Top products</strong></p><ul><li>a</li></ul><p><strong>Next</strong></p><p>text<br>#1 seller</p>');
});

test('Plotly text cannot contain markup, and the figure is not modified', () => {
  const figure = { data: [{ type: 'bar', x: ['<a href="https://evil.example">x</a>', 'A & B', 2024], y: [1, null, 2.5], name: '<b>n</b>' }],
    layout: { title: '<i>t</i>', xaxis: { title: 'a<br>b' } } };
  const before = structuredClone(figure);
  const safe = shared.plotlySafe(figure);
  assert.ok(!/[<>]/.test(JSON.stringify(safe)));
  assert.deepEqual(safe.data[0].x.slice(1), ['A &amp; B', 2024]);
  assert.deepEqual(safe.data[0].y, [1, null, 2.5]);
  assert.deepEqual(figure, before);
});

test('the renderer keeps the original layout and handles pies', async () => {
  const calls = [];
  globalThis.Plotly = { newPlot: async (...args) => calls.push(args) };
  await shared.renderPlotlyChart('el', { data: [{ type: 'bar', x: ['a'], y: [1] }], layout: { title: 'T', barmode: 'group', xaxis: { title: 'x', type: 'category' }, yaxis: { title: 'y' } } });
  await shared.renderPlotlyChart('el', { data: [{ type: 'pie', labels: ['a'], values: [1] }], layout: { title: 'P' } }, { scrollZoom: false });
  const [, , bar, barConfig] = calls[0], [, , pie, pieConfig] = calls[1];
  assert.equal(bar.barmode, 'group');
  assert.equal(bar.title.text, 'T');
  assert.deepEqual(bar.xaxis, { title: { text: 'x', standoff: 14 }, type: 'category', automargin: true });
  assert.deepEqual(barConfig, { responsive: true, displayModeBar: false, scrollZoom: true });
  assert.equal(pie.xaxis, undefined);
  assert.equal(pieConfig.scrollZoom, false);
  delete globalThis.Plotly;
});

test('history keeps the last six messages, trims them and skips unfinished questions', () => {
  assert.deepEqual(ai.buildAiHistory([]), []);
  const turns = [done('q1', 'a1'), done('q2', 'a2'), { question: 'bad', status: 'failed', answer: '' }, done('q3', 'a3'), done('q4', 'x'.repeat(3000)), { question: 'now', status: 'pending', answer: '' }];
  const history = ai.buildAiHistory(turns);
  assert.deepEqual(history.map(item => item.role), ['user', 'assistant', 'user', 'assistant', 'user', 'assistant']);
  assert.deepEqual(history.slice(0, 5).map(item => item.content), ['q2', 'a2', 'q3', 'a3', 'q4']);
  assert.equal(history[5].content.length, 2000);
  const emoji = ai.buildAiHistory([done('q', '😀'.repeat(2500))])[1].content;
  assert.equal(Array.from(emoji).length, 2000);
  assert.ok(emoji.isWellFormed());
});

test('starter questions use only columns that can answer them', () => {
  const eda = {
    numerical: { Year: { count: 9 }, empty: { count: 0 }, sales: { count: 9 }, units: { count: 9 } },
    categorical: { note: { unique: 900 }, constant: { unique: 1 }, product: { unique: 4 } },
    dates: { order_date: { range_days: 400 } },
    correlation: { sales: { units: 0.5 } }
  };
  assert.deepEqual(ai.buildStarterQuestions(eda), [
    'Which "product" has the highest total "sales"?',
    'Show the total "sales" per month of "order_date" with a line chart.',
    'How strongly are "sales" and "units" correlated?',
    'Are there any data quality issues I should know about?'
  ]);
  assert.match(ai.buildStarterQuestions({ numerical: { unit_price: { count: 2 } }, categorical: { shop: { unique: 2 } } })[0], /highest average "unit_price"/);
  assert.match(ai.buildStarterQuestions({ dates: { d: { range_days: 5 } } })[0], /per day of "d"/);
  const constant = ai.buildStarterQuestions({ numerical: { a: { count: 3 }, b: { count: 3 } }, correlation: { a: { b: null } } });
  assert.ok(!constant.some(question => question.includes('correlated')));
  for (const small of [{}, { categorical: { name: { unique: 500 } } }, { numerical: { Year: { count: 3 } } }, eda]) {
    const questions = ai.buildStarterQuestions(small);
    assert.ok(questions.length <= 4 && questions.length >= 2);
    assert.equal(new Set(questions).size, questions.length);
  }
});

test('Enter sends except with Shift or during IME composition', () => {
  const key = extra => ai.isAiSendKey({ key: 'Enter', shiftKey: false, isComposing: false, keyCode: 13, ...extra });
  assert.equal(key(), true);
  assert.equal(key({ shiftKey: true }), false);
  assert.equal(key({ isComposing: true }), false);
  assert.equal(key({ keyCode: 229 }), false);
  assert.equal(key({ key: 'a' }), false);
});

test('figures are readable and group labels are untouched', () => {
  assert.equal(ai.formatAiCell(1234567.891, true), '1,234,567.891');
  assert.equal(ai.formatAiCell(0.0001235, true), '0.0001235');
  assert.equal(ai.formatAiCell(86.11, true, true), '86.11%');
  assert.equal(ai.formatAiCell(2024, false), '2024');
  assert.equal(ai.formatAiCell(null, true), '—');
  assert.equal(ai.formatAiCell('2025-01-01', true), '2025-01-01');
});

test('evidence shows filters, rows used, truncation and escaped values', () => {
  const html = ai.renderAiEvidence({
    arguments: { metrics: [{ function: 'sum', column: 'sales' }], group_by: [{ column: 'Year' }],
      filters: [{ column: 'city', operator: 'eq', value: '<b>X</b>' }, { column: 'n', operator: 'in', value: [1, 2] }, { column: 'z', operator: 'not_missing' }] },
    labels: { Year: 'Year', sum_sales: 'Total sales', sum_sales_percent: 'Total sales (% of overall)' },
    result: { columns: ['Year', 'sum_sales', 'sum_sales_percent'], rows: [{ Year: 2024, sum_sales: 2200, sum_sales_percent: 86.11 }],
      rows_total: 5000, rows_matched: 1200, total_groups: 30, returned_groups: 1, truncated: true, overall: { sum_sales: 2555 }, warnings: [] }
  });
  for (const text of ['Total sales by Year', 'city = &quot;&lt;b&gt;X&lt;/b&gt;&quot;', 'n is one of 1, 2', 'z is not missing',
    '1,200 of 5,000', 'showing 1 of 30 groups', '<td>2024</td>', '2,200', '86.11%', '2,555', '>Total sales (% of overall)</th>']) assert.ok(html.includes(text), text);
  assert.ok(!html.includes('<b>X'));
  assert.ok(!html.includes('sum_sales') && !html.includes('Key figures'));
});

test('the date summary shows ties, empty values and escaped labels', () => {
  const labels = { s: 'Total <b>Sales</b>' };
  const html = ai.renderAiDateSummary({ groups_covered: 48, groups_without_date: 1, metrics: { s: {
    first: { group: '2011-01', value: null }, last: { group: '2014-12', value: 503143.69 },
    highest: { value: 4, groups: ['2011-02', '2011-03'], group_count: 5 }, lowest: null, empty_groups: 1 } } }, labels);
  for (const text of ['all 48 dated groups', '— (2011-01)', '503,143.69 (2014-12)', '4 (2011-02; 2011-03 and 3 more)', '<td>—</td>',
    '1 group has no value', 'without a readable date', 'Total &lt;b&gt;Sales&lt;/b&gt;']) assert.ok(html.includes(text), text);
  const pairs = ai.renderAiDateSummary({ groups_covered: 3, metrics: { s: {
    highest: { value: 5, groups: [['<i>b</i>', '2025-01']], group_count: 1 }, lowest: { value: 1, groups: [['a', '2025-01']], group_count: 1 } } } }, labels);
  assert.ok(pairs.includes('5 (&lt;i&gt;b&lt;/i&gt;, 2025-01)') && !pairs.includes('>First<'));
});
test('answers without any calculation are flagged', () => {
  const base = { answer: 'Hi', charts: [], evidence: [], warnings: ['<i>w</i>'], usage: { input_tokens: 1200, output_tokens: 5, model_calls: 1 } };
  const none = ai.renderAiAnswer({ ...base, tools_used: [] });
  assert.ok(none.includes('No calculation was run'));
  assert.ok(none.includes('&lt;i&gt;w'));
  assert.ok(none.includes('1,200 input + 5 output tokens · 1 model call<'));
  assert.ok(ai.renderAiAnswer({ ...base, tools_used: ['get_statistics'] }).includes('column statistics'));
});

test('every error code the backend can return has a message', () => {
  const backend = path.join(__dirname, '..', '..', 'backend');
  const source = ['main.py', 'services/ai_client.py'].map(file => fs.readFileSync(path.join(backend, file), 'utf8')).join('\n');
  const codes = new Set(source.match(/'(ai_(?:not_configured|busy|[a-z]+_[a-z_]+|timeout|unavailable)|worksheet_changed|dataset_not_found)'/g).map(code => code.slice(1, -1)));
  assert.ok(codes.size >= 13, [...codes].join());
  for (const code of codes) assert.ok(ai.AI_ERRORS[code]?.message, code);
  assert.equal(ai.describeAiError({ code: 'ai_busy' }).retry, true);
  assert.equal(ai.describeAiError({ code: 'worksheet_changed' }).reload, true);
  assert.ok(!ai.describeAiError({ code: 'ai_invalid_key' }).retry);
  assert.match(ai.describeAiError(new Error('x'), 'cancelled').message, /Cancelled/);
  assert.match(ai.describeAiError(new Error('x'), 'timeout').message, /too long/);
  assert.match(ai.describeAiError({ status: 422 }).message, /not accepted/);
  assert.match(ai.describeAiError({ code: 'constructor', status: 500 }).message, /could not be answered/);
  assert.match(ai.describeAiError(new TypeError('Failed to fetch')).message, /Could not reach/);
});
