# DataPilot AI: handover

Updated 2026-12-15, after the AI Analyst was added. This replaces the earlier handover of the same date, which predates that feature. Setup and user documentation are in the [README](../README.md).

## Purpose

A local web application for exploring one CSV or Excel dataset at a time: profile, quality checks, statistics, chart builder, JSON report, and an optional AI Analyst that answers questions in plain language. It is a single-user prototype, not a production service.

## Architecture

- **Backend:** FastAPI and Pandas, one process, port 8000. Datasets live in an in-memory registry protected by a lock. They expire after 1 hour without use or 24 hours in total.
- **Frontend:** one HTML page with vanilla JavaScript, Bootstrap, and Plotly, port 5501. There is no build step. Pages are selected by the URL hash. Bootstrap, Plotly, and fonts come from CDNs.
- **AI:** DeepSeek through the OpenAI Python SDK, called only by the backend. The browser never receives the API key.
- **Active worksheet:** stored on the backend per dataset. Switching replaces the data frame and its column cache.

## File map

| Path | Role |
| --- | --- |
| `backend/main.py` | Dataset registry, all endpoints, AI concurrency limit |
| `backend/services/data_processor.py` | File reading, row and column limits |
| `backend/services/data_profiler.py` | Column types, profile, preview |
| `backend/services/data_cleaner.py` | Quality report |
| `backend/services/data_analyzer.py` | Statistics and chart builder data |
| `backend/services/data_query.py` | Filter, group, and aggregate layer; column cache; date summaries |
| `backend/services/ai_client.py` | AI settings, DeepSeek call, safe error messages |
| `backend/services/ai_tools.py` | The three AI tools, their validation, AI charts |
| `backend/services/ai_chat.py` | System prompt and the question loop |
| `backend/scripts/ai_smoke.py` | Live check against DeepSeek (billed) |
| `backend/tests/` | Backend tests |
| `frontend/index.html`, `frontend/css/style.css` | Page and styles |
| `frontend/js/shared.js` | HTML escaping and shared Plotly rendering |
| `frontend/js/ai.js` | AI Analyst page |
| `frontend/js/app.js` | Everything else: routing, upload, pages, chart builder |
| `frontend/tests/ai.test.js` | Tests for the AI page's helper functions |
| `scripts/` | `npm start` launcher and the auto-refresh frontend server |

Script order in `index.html` matters: Plotly, `shared.js`, `ai.js`, `app.js`.

## Endpoints

All are under `/api`. `GET /health`, `POST /upload`, `GET /ai/status`, and for `/dataset/{id}`: `DELETE` on the dataset itself, `GET` on `/preview`, `/profile`, `/quality`, `/eda`, `/columns`, `/chart`, `/export`, and `POST` on `/worksheet` and `/ask`.

`/ask` takes `question` (up to 1,000 characters), `history` (up to 6 items of 2,000 characters), and `expected_sheet`. It returns `answer`, `charts`, `evidence`, `tools_used`, `selected_sheet`, `warnings`, and `usage`. Errors carry a code in the `X-Error-Code` header, such as `ai_not_configured` or `worksheet_changed`.

## AI flow

1. The page sends the question, recent messages, and the worksheet it expects.
2. The backend takes one snapshot of the dataset and sends DeepSeek the file name, sheet name, row count, column names, types, and missing counts. It sends no rows.
3. The model requests tools. The backend validates the arguments, calculates with Pandas, and returns summaries. Those summaries can contain cell values, such as customer names used as groups.
4. The model writes the answer. The page shows it with any charts and the calculations under "How this was calculated".

| Tool | Returns |
| --- | --- |
| `get_quality` | Duplicate rows and column issues |
| `get_statistics` | Statistics for up to 10 chosen columns, and their correlations |
| `query_data` | Filtered, grouped, sorted aggregates with overall values; a date summary when grouped by a date part; optionally a bar, line, or pie chart |

Limits per question: 5 model calls, 8 tool calls, about 90 seconds, 3 charts, 100 groups per query, 12,000 characters per tool result. At most 3 questions run at once. The last allowed model call cannot request tools, so it must answer.

The model never runs code or SQL. Figures are calculated by the backend, but the answer's wording is controlled only by the system prompt and is not checked by code.

## Environment variables

Read from `backend/.env` (ignored by Git) or the real environment, which takes priority. Template: `backend/.env.example`.

- AI: `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL`, `DEEPSEEK_TIMEOUT_SECONDS`, `DEEPSEEK_MAX_OUTPUT_TOKENS`
- Dataset expiry (optional, not in the template): `DATASET_IDLE_TTL_SECONDS`, `DATASET_MAX_LIFETIME_SECONDS`, `DATASET_CLEANUP_INTERVAL_SECONDS`

## Run and test

Install as described in the README, then run from the project root:

```powershell
npm start
```

Tests never contact DeepSeek:

```powershell
cd backend
.venv\Scripts\python.exe -m unittest discover -s tests
cd ..
node --test frontend/tests/ai.test.js
```

`backend\.venv\Scripts\python.exe backend\scripts\ai_smoke.py` makes real, billed calls.

## What was verified

| Check | How |
| --- | --- |
| Calculations, tools, limits, errors, privacy of logs | Backend tests. AI replies are scripted and go through the real SDK without a network. |
| AI page helpers | Node tests |
| AI page in a browser | Headless Edge with scripted AI replies: 50 checks passed. That script is not in the repository. It was not repeated after the last two prompt rules were added. |
| Real DeepSeek answers | The project owner ran the smoke script and live browser questions. Figures matched, and the model declined to forecast. |
| Existing features, page auto-refresh, Ctrl+C shutdown | Checked manually by the project owner |

Two prompt rules were added after the live checks: row counts must not be called orders or customers, and chart positions must not be described. Tests confirm that the rules are sent, not that the model always follows them.

## Known limitations

- Datasets are held in memory and lost on restart.
- There is no authentication and no rate limit per user. Use it locally only: anyone who can reach the backend can spend the API key's balance.
- AI wording can be wrong. Check "How this was calculated".
- Cancel may not stop token use.
- The first query on a very large text-date column is slow: 11 to 24 seconds for 250,000 different dates, then under 0.1 seconds.
- Incomplete first or last months are not flagged.
- Ambiguous dates such as `03/04/2025` are read as month/day, with a warning in AI answers.
- The navigation menu is hidden at 650 pixels wide and below. `#ai` in the address still opens the AI page.
- The 90-second limit cannot interrupt a calculation that is already running.
- Grouping by a date and a second column gives no first or last value in the date summary.

## Deferred issues

Found in the first code inspection and not changed:

- Upload parsing runs on the server's event loop, so other requests wait during a large upload.
- Switching worksheets holds the registry lock while Excel is parsed, which blocks access to every dataset.
- Row limits apply only after the whole file is parsed. There is no limit on the number of datasets or their total memory.
- The chart builder heatmap shows undefined correlations as 0.
- Chart builder limits are not shown to the user: at most 20 groups, and line and scatter charts use only the first 5,000 rows, taken before sorting by date.
- A count chart with a Y column selects its top categories by row count.
- The dashboard can still show a summary of a deleted dataset.
- From reading the code, not reproduced: infinite values may break the statistics and chart responses, and text dates with mixed time zones may fail to upload.

## Suggested next steps

1. Add a menu for narrow screens.
2. Flag incomplete first and last periods in date results.
3. Add a day-first or month-first choice for ambiguous dates.
4. Move upload and worksheet parsing off the event loop and outside the lock, and cap total memory.
5. Show the chart builder's row and group limits to the user.
6. Before any use beyond one computer, add authentication, rate limits per user, and a spending limit.
