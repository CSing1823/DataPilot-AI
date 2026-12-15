// Helpers shared by the dashboard (app.js) and the AI page (ai.js).

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));
}

// Plotly turns a small set of HTML tags in titles, labels and names into links and
// markup. Column names and cell values are untrusted, so show them as literal text.
function plotlySafe(value) {
  if (typeof value === 'string') return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  if (Array.isArray(value)) return value.map(plotlySafe);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, plotlySafe(item)]));
  }
  return value;
}

async function renderPlotlyChart(element, figure, config = {}) {
  const { data, layout } = plotlySafe({ data: figure.data, layout: figure.layout });
  const xAxis = layout.xaxis || {}, yAxis = layout.yaxis || {};
  await Plotly.newPlot(element, data, {
    ...layout, autosize: true, height: 390, paper_bgcolor: '#fff', plot_bgcolor: '#fff',
    font: { family: 'DM Sans', color: '#6d7890', size: 11 },
    title: { text: layout.title?.text || layout.title || 'Data visualization', x: 0.02, xanchor: 'left', y: 0.98, yanchor: 'top', pad: { b: 16 } },
    ...(data[0]?.type === 'pie' ? {} : {
      xaxis: { ...xAxis, automargin: true, title: { text: typeof xAxis.title === 'string' ? xAxis.title : xAxis.title?.text || 'X', standoff: 14 } },
      yaxis: { ...yAxis, automargin: true, title: { text: typeof yAxis.title === 'string' ? yAxis.title : yAxis.title?.text || 'Y', standoff: 14 } }
    }),
    margin: { l: 68, r: 32, t: 78, b: 82 }
  }, { responsive: true, displayModeBar: false, scrollZoom: true, ...config });
}

// Lets Node test these helpers; browsers load this file as a plain script.
if (typeof module !== 'undefined') module.exports = { esc, plotlySafe, renderPlotlyChart };
