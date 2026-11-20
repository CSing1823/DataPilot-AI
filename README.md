# DataPilot AI

DataPilot AI is a local data analytics application for exploring CSV and Excel datasets. It provides dataset profiling, quality checks, exploratory statistics, interactive charts, and a downloadable JSON report. It is a development-stage local prototype, not a production-ready SaaS product.

## Features

- Upload CSV, XLSX, and XLS files up to 20 MB.
- Inspect a workbook's worksheets independently. The first worksheet loads by default; select another worksheet to refresh its profile, preview, quality report, exploratory analysis, and available visualization fields. Worksheets are never merged.
- Review row and column counts, missing and duplicate values, inferred column types, a data preview, quality checks, and cleaning suggestions.
- Explore numerical summaries, category frequencies, date ranges, and correlations.
- Build Plotly histograms, box plots, bar charts, line charts, scatter plots, pie charts, and correlation heatmaps.
- Assign fields to chart roles by drag and drop, or use the dropdown controls. Fields are grouped by inferred type. Bar and pie charts support COUNT, SUM, AVERAGE, MIN, and MAX; applicable charts can be grouped by a categorical or identifier field.
- Delete a dataset through the application-styled confirmation dialog.
- Download a pretty-printed JSON report with the existing `filename`, `profile`, `quality`, and `eda` sections.
- Keep datasets temporarily in backend memory. Data is removed when the backend restarts or the dataset expires.

## Technology

- Backend: Python, FastAPI, Uvicorn, Pandas, NumPy, OpenPyXL, and xlrd.
- Frontend: HTML, CSS, Bootstrap 5, and vanilla JavaScript.
- Charts: Plotly.js.
- Local development orchestration: Node.js, `concurrently`, and `http-server` for the standalone frontend command.

Bootstrap, Plotly.js, and fonts are loaded from CDNs and require an internet connection in the browser.

## Run locally on Windows

From the project root, create the Python environment and install backend dependencies once:

```powershell
cd D:\DataPilot-AI
py -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

Install the existing Node development dependencies and start both services:

```powershell
npm install
npm start
```

`npm start` runs the FastAPI backend with Uvicorn's Python reload and starts the custom frontend development server. It watches HTML files in `frontend/`, CSS files in `frontend/css/`, and JavaScript files in `frontend/js/`, then asks connected pages to reload after relevant edits. The API is available at **http://127.0.0.1:8000** and its interactive documentation is at **http://127.0.0.1:8000/docs**. The dashboard is at **http://127.0.0.1:5501**.

The parent command supervises both services. Press **Ctrl+C** in the same terminal to request shutdown. Clean process-tree shutdown has not been verified in every Windows terminal environment.

### Standalone service commands

These commands start one service at a time from the project root:

```powershell
npm run start:backend
npm run start:frontend
```

`start:backend` uses the project's `backend\.venv` and enables Uvicorn reload. `start:frontend` uses the existing `http-server` package on port 5501; unlike `npm start`, it does not inject the development live-reload client.

The frontend uses `http://127.0.0.1:8000/api` by default. Set `window.DATAPILOT_API` before `app.js` to override the API base URL. The API's local CORS configuration allows the dashboard origins `http://127.0.0.1:5501` and `http://localhost:5501`.

## API overview

All routes are prefixed with `/api`.

| Method | Route | Description |
| --- | --- | --- |
| `GET` | `/health` | Check backend status. |
| `POST` | `/upload` | Upload a file using multipart field `file`; Excel responses include sheet names and the selected first sheet. |
| `DELETE` | `/dataset/{id}` | Delete a dataset; returns HTTP 204 on success and 404 when missing or expired. |
| `GET` | `/dataset/{id}/preview` | Get the current worksheet's preview. |
| `GET` | `/dataset/{id}/profile` | Get profile data and, for workbooks, worksheet metadata. |
| `POST` | `/dataset/{id}/worksheet` | Select an Excel worksheet using JSON body `{"sheet_name":"Orders"}`. |
| `GET` | `/dataset/{id}/quality` | Get data quality results for the active sheet. |
| `GET` | `/dataset/{id}/eda` | Get exploratory summaries for the active sheet. |
| `GET` | `/dataset/{id}/columns` | Get inferred column types. |
| `GET` | `/dataset/{id}/chart` | Generate a chart from the active sheet. |
| `GET` | `/dataset/{id}/export` | Download the formatted JSON report. |

Chart requests accept `chart_type`, `x`, `y`, `aggregation`, `group_by`, and `columns` query parameters as applicable. For example:

```text
/api/dataset/{id}/chart?chart_type=bar&x=Category&y=Sales&aggregation=sum&group_by=Region
```

Supported chart types are `histogram`, `box`, `bar`, `line`, `scatter`, `pie`, and `heatmap`. `aggregation` supports `sum`, `average`, `count`, `min`, and `max`; non-count aggregation requires a numerical Y measure for bar and pie charts. Heatmap `columns` is a JSON-encoded list of numerical fields. Incompatible chart configurations return HTTP 422.

## Current limitations

- This is a local single-process prototype with no authentication or persistent storage. Restarting the backend clears datasets.
- Upload processing is limited to 20 MB, 250,000 rows, and 300 columns per sheet. XLS files require xlrd. Excel formulas are read as values and are not executed.
- API CORS is configured for local development origins; review and restrict it before any deployment.
- Cleaning suggestions are informational. The uploaded source data is not modified.
