# DataPilot AI

A local web app that profiles, checks, and charts CSV and Excel data, and answers questions about it in plain language using figures calculated by Pandas, not by the AI model.

This is a working prototype for use on your own computer, not a production service. See [Current limitations](#current-limitations).

## Key features

- **Ask your data questions.** The optional AI Analyst turns a question into calculations, then shows its answer with charts and the tables, filters, and row counts behind it.
- **Automatic profiling.** See column types, missing values, duplicates, summary statistics, and correlations after an upload.
- **Data quality report.** Find missing, duplicate, and constant data, and numbers stored as text, with cleaning suggestions.
- **Chart builder.** Drag and drop fields to build histograms, box plots, bar, line, scatter, and pie charts, and correlation heatmaps.
- **Excel worksheets.** Switch between the worksheets of a workbook; each is analyzed separately.
- **JSON report.** Download the profile, quality, and statistics results.

## Tech stack

| Area | Technology |
| --- | --- |
| Backend | Python, FastAPI, Uvicorn, Pandas, NumPy, OpenPyXL, xlrd |
| Frontend | HTML, CSS, vanilla JavaScript, Bootstrap 5, Plotly.js |
| AI (optional) | DeepSeek API with tool calling, through the OpenAI Python SDK |
| Tests | Python `unittest` and the Node.js test runner, with no calls to the AI service |

## Architecture

```mermaid
flowchart LR
    UI["Browser<br/>JavaScript and Plotly"] -->|REST| API["FastAPI backend"]
    API --> Store["Datasets in memory"]
    API --> Calc["Pandas calculations"]
    Store --> Calc
    API <-->|"question, column details, results"| LLM["DeepSeek API"]
```

- **The model chooses the calculation; the backend performs it.** The model can call only three read-only tools, and the backend validates every argument. It never runs code or SQL written by the model.
- **Answers can be checked.** Each answer includes the calculations it used. Only the wording comes from the model.
- **Limited data sharing.** Complete rows and files are not sent to DeepSeek, but calculated results can include cell values. See [What is sent to DeepSeek](#what-is-sent-to-deepseek).
- **Bounded cost.** Each question has limits on model calls, calculations, and time.

[docs/HANDOVER.md](docs/HANDOVER.md) has the file map, the AI flow, and known technical issues.

## Run locally on Windows

Requires Python, Node.js, and Git. Tested with Python 3.13 and Node.js 24. Bootstrap, Plotly.js, and fonts load from CDNs, so the browser needs an internet connection.

Get the code, create the Python environment, and install the dependencies once:

```powershell
git clone https://github.com/CSing1823/DataPilot-AI.git
cd DataPilot-AI
py -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
npm install
```

Start both services:

```powershell
npm start
```

Then open **http://127.0.0.1:5501**. To use the AI Analyst, also follow its [setup](#setup).

`npm start` runs the FastAPI backend with Uvicorn's Python reload and starts the custom frontend development server. It watches HTML files in `frontend/`, CSS files in `frontend/css/`, and JavaScript files in `frontend/js/`, then asks connected pages to reload after relevant edits. The API is available at **http://127.0.0.1:8000** and its interactive documentation is at **http://127.0.0.1:8000/docs**. The dashboard is at **http://127.0.0.1:5501**.

The parent command supervises both services. Press **Ctrl+C** in the same terminal to stop both.

### Standalone service commands

These commands start one service at a time from the project root:

```powershell
npm run start:backend
npm run start:frontend
```

`start:backend` uses the project's `backend\.venv` and enables Uvicorn reload. `start:frontend` uses the existing `http-server` package on port 5501; unlike `npm start`, it does not inject the development live-reload client.

The frontend uses `http://127.0.0.1:8000/api` by default. Set `window.DATAPILOT_API` before `app.js` to override the API base URL. The API's local CORS configuration allows the dashboard origins `http://127.0.0.1:5501` and `http://localhost:5501`.

## AI Analyst

The AI Analyst is optional. Without an API key, the rest of the application works normally and the AI page shows setup instructions.

### Setup

Create `backend\.env` from the example, add your DeepSeek API key after `DEEPSEEK_API_KEY=`, and restart the backend:

```powershell
if (-not (Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
notepad backend\.env
```

`backend\.env` is ignored by Git. Never commit it or share the key. Real environment variables take priority over the file.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | none | Required for AI questions. |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | API address. |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Model name. |
| `DEEPSEEK_TIMEOUT_SECONDS` | `45` | Time limit for one model call, including its retry. |
| `DEEPSEEK_MAX_OUTPUT_TOKENS` | `1500` | Output limit for one model call. |

Dataset expiry can be changed in the same file, in seconds: `DATASET_IDLE_TTL_SECONDS` (default `3600`), `DATASET_MAX_LIFETIME_SECONDS` (`86400`), and `DATASET_CLEANUP_INTERVAL_SECONDS` (`300`).

### What is sent to DeepSeek

Nothing is sent until you ask a question. The page asks for confirmation before the first question in each browser session. Each question then sends:

- the file name, worksheet name, row and column counts, and column names with their types and missing counts;
- your question and up to six recent chat messages;
- the results of the calculations the model requests: data quality counts, summary statistics, frequent category values, grouped results, and suggested values when a filter matches nothing.

These results **can include names or other values from cells**, for example when grouping by a customer name. Complete rows and the full file are not sent. Do not use the AI Analyst with confidential data unless you are authorised to share it. DeepSeek's own terms apply to what it receives.

The chat is kept only in the browser page's memory. It is cleared when you reload the page or when the dataset or worksheet changes. The application does not write questions, answers, or data values to its logs.

### Cost limits

Every question uses your DeepSeek account. One question is limited to 1,000 characters, 5 model calls, 8 calculations, and about 90 seconds, and at most 3 questions run at once. Each answer shows its token usage. Cancelling a question stops waiting for it, but the backend may finish it and the tokens can still be billed. This application has no daily or total spending limit.

### Known limitations

- The figures are calculated by the backend, but the AI's wording can still be wrong or misread the question. Check important answers under "How this was calculated".
- There is no login and no rate limit per user, only the shared limit of 3 questions at once. Use the application locally only.
- **Cancel** may not stop token use, because the backend can finish the question.
- It describes the uploaded data only. It does not forecast values or create automated reports.
- It analyzes one worksheet at a time and does not combine worksheets or files.
- Grouped results show at most 100 groups. Partial lists are marked.
- Dates such as `03/04/2025` can mean two different days. They are read as month/day, with a warning, and there is no setting to change this.
- The first or last month (or other period) in the data may be incomplete. This is not flagged, so it can look like a drop.
- The first date question on a large file with text dates can be slow. About 11 to 24 seconds was measured for 250,000 different date values; later questions reuse the result.
- On screens up to 650 pixels wide the navigation menu is hidden. Add `#ai` to the page address to reach the AI Analyst.

## Tests

Run the backend tests from the `backend` folder, and the frontend helper tests from the project root. Neither contacts DeepSeek:

```powershell
cd backend
.venv\Scripts\python.exe -m unittest discover -s tests
cd ..
node --test frontend/tests/ai.test.js
```

The smoke script asks DeepSeek four real, **billed** questions about a small synthetic dataset and prints the expected values for comparison. It needs an API key:

```powershell
backend\.venv\Scripts\python.exe backend\scripts\ai_smoke.py
```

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
| `GET` | `/ai/status` | Check whether the AI Analyst is configured, and the model name. |
| `POST` | `/dataset/{id}/ask` | Ask a question using JSON body `{"question":"...","history":[],"expected_sheet":null}`. |

Chart requests accept `chart_type`, `x`, `y`, `aggregation`, `group_by`, and `columns` query parameters as applicable. For example:

```text
/api/dataset/{id}/chart?chart_type=bar&x=Category&y=Sales&aggregation=sum&group_by=Region
```

Supported chart types are `histogram`, `box`, `bar`, `line`, `scatter`, `pie`, and `heatmap`. `aggregation` supports `sum`, `average`, `count`, `min`, and `max`; non-count aggregation requires a numerical Y measure for bar and pie charts. Heatmap `columns` is a JSON-encoded list of numerical fields. Incompatible chart configurations return HTTP 422.

## Current limitations

- Datasets are kept only in the backend's memory. Restarting the backend clears them. By default they also expire after 1 hour without use, or 24 hours after upload.
- This is a single-process prototype with no authentication and no rate limiting per user, so run it on your own computer only. Anyone who can reach the backend can use its AI key to ask questions.
- Upload processing is limited to 20 MB, 250,000 rows, and 300 columns per sheet. XLS files require xlrd. Excel formulas are read as values and are not executed.
- API CORS is configured for local development origins; review and restrict it before any deployment.
- Large uploads and worksheet changes can make other requests wait. There is no limit on the number of datasets or their total memory.
- On screens up to 650 pixels wide the navigation menu is hidden.
- Cleaning suggestions are informational. The uploaded source data is not modified.
