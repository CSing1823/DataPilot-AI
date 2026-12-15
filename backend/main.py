"""DataPilot AI Stage 1 API."""
import asyncio
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, UploadFile, File, HTTPException
from pydantic import BaseModel, Field, StringConstraints
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from uuid import uuid4
from pathlib import Path
from threading import BoundedSemaphore, RLock
from time import monotonic
from typing import Annotated, Literal
import os
import json
import logging
import math
from services.data_processor import read_dataset, excel_sheet_names
from services.data_profiler import profile, preview
from services.data_cleaner import quality
from services.data_analyzer import analyze, chart_data
from services.data_query import ColumnCache
from services import ai_chat, ai_client

# Read settings from backend/.env before any of them are used below.
ai_client.load_environment()

def _positive_seconds(name, default):
    try:
        value = float(os.getenv(name, default))
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f'{name} must be a positive number of seconds.') from exc
    if not math.isfinite(value) or value <= 0:
        raise RuntimeError(f'{name} must be a positive number of seconds.')
    return value


DATASET_IDLE_TTL_SECONDS = _positive_seconds('DATASET_IDLE_TTL_SECONDS', 3600)
DATASET_MAX_LIFETIME_SECONDS = _positive_seconds('DATASET_MAX_LIFETIME_SECONDS', 86400)
DATASET_CLEANUP_INTERVAL_SECONDS = _positive_seconds('DATASET_CLEANUP_INTERVAL_SECONDS', 300)


class DatasetRegistry:
    """Thread-safe in-memory dataset storage with idle and absolute expiry."""

    def __init__(self, idle_ttl=DATASET_IDLE_TTL_SECONDS,
                 max_lifetime=DATASET_MAX_LIFETIME_SECONDS, clock=monotonic):
        if (not math.isfinite(idle_ttl) or not math.isfinite(max_lifetime) or
                idle_ttl <= 0 or max_lifetime <= 0):
            raise ValueError('Dataset lifetimes must be finite positive numbers.')
        self.idle_ttl = idle_ttl
        self.max_lifetime = max_lifetime
        self.clock = clock
        self.lock = RLock()
        self.datasets = {}

    def _expired(self, entry, now):
        return (now - entry['last_access_at'] >= self.idle_ttl or
                now - entry['created_at'] >= self.max_lifetime)

    def add(self, dataset_id, frame, filename, workbook_content=None, sheet_names=None,
            selected_sheet=None):
        with self.lock:
            now = self.clock()
            entry = {'frame': frame, 'filename': filename,
                     'created_at': now, 'last_access_at': now,
                     'workbook_content': workbook_content,
                     'sheet_names': list(sheet_names or []),
                     'selected_sheet': selected_sheet,
                     'column_cache': ColumnCache(frame)}
            self.datasets[dataset_id] = entry
        return dict(entry)

    def get(self, dataset_id):
        with self.lock:
            now = self.clock()
            entry = self.datasets.get(dataset_id)
            if entry is None:
                return None
            if self._expired(entry, now):
                del self.datasets[dataset_id]
                return None
            entry['last_access_at'] = now
            return dict(entry)

    def delete(self, dataset_id):
        with self.lock:
            now = self.clock()
            entry = self.datasets.get(dataset_id)
            if entry is None:
                return False
            if self._expired(entry, now):
                del self.datasets[dataset_id]
                return False
            del self.datasets[dataset_id]
            return True

    def cleanup_expired(self):
        with self.lock:
            now = self.clock()
            expired_ids = [dataset_id for dataset_id, entry in self.datasets.items()
                           if self._expired(entry, now)]
            for dataset_id in expired_ids:
                del self.datasets[dataset_id]
        return len(expired_ids)

    def select_sheet(self, dataset_id, sheet_name):
        """Atomically replace the active frame with one independent worksheet."""
        with self.lock:
            now = self.clock()
            entry = self.datasets.get(dataset_id)
            if entry is None:
                return None
            if self._expired(entry, now):
                del self.datasets[dataset_id]
                return None
            if sheet_name not in entry['sheet_names'] or entry['workbook_content'] is None:
                raise ValueError('Select a worksheet from this workbook.')
            frame = read_dataset(entry['filename'], entry['workbook_content'], sheet_name)
            entry['frame'] = frame
            entry['column_cache'] = ColumnCache(frame)
            entry['selected_sheet'] = sheet_name
            entry['last_access_at'] = now
            return dict(entry)


dataset_registry = DatasetRegistry()
# Keep the module-level name available for local tooling while routes use the
# registry methods so all lifecycle operations share the same lock.
datasets = dataset_registry.datasets


def get_dataset(dataset_id):
    entry = dataset_registry.get(dataset_id)
    if entry is None:
        raise HTTPException(404, 'Dataset not found. Upload it again; datasets are temporary.',
                            headers={'X-Error-Code': 'dataset_not_found'})
    return entry


def cleanup_expired_datasets():
    return dataset_registry.cleanup_expired()


async def _dataset_cleanup_loop():
    while True:
        await asyncio.sleep(DATASET_CLEANUP_INTERVAL_SECONDS)
        cleanup_expired_datasets()


@asynccontextmanager
async def lifespan(app):
    cleanup_expired_datasets()
    cleanup_task = asyncio.create_task(_dataset_cleanup_loop())
    app.state.dataset_cleanup_task = cleanup_task
    try:
        yield
    finally:
        cleanup_task.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup_task


app = FastAPI(title='DataPilot AI API', version='1.0.0', description='Local Stage 1 data analytics engine', lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=['http://127.0.0.1:5501', 'http://localhost:5501'],
    allow_methods=['*'],
    allow_headers=['*'],
    expose_headers=['X-Error-Code'],
)
MAX_UPLOAD = 20 * 1024 * 1024


class WorksheetSelection(BaseModel):
    sheet_name: str


class HistoryItem(BaseModel):
    role: Literal['user', 'assistant']
    content: str = Field(min_length=1, max_length=2000)


class AIQuestion(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    history: list[HistoryItem] = Field(default_factory=list, max_length=6)
    expected_sheet: str | None = None


MAX_CONCURRENT_QUESTIONS = 3
ai_slots = BoundedSemaphore(MAX_CONCURRENT_QUESTIONS)
logger = logging.getLogger('datapilot')


def _ai_http_error(status, code, message):
    return HTTPException(status, message, headers={'X-Error-Code': code})

@app.get('/api/health')
def health(): return {'status':'ok','service':'DataPilot AI API'}

@app.post('/api/upload')
async def upload(file: UploadFile = File(...)):
    name = Path(file.filename or '').name
    if Path(name).suffix.lower() not in {'.csv','.xlsx','.xls'}: raise HTTPException(400, 'Upload a CSV, XLSX, or XLS file.')
    content = await file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD: raise HTTPException(413, 'File exceeds the 20 MB upload limit.')
    sheet_names = []
    selected_sheet = None
    try:
        if Path(name).suffix.lower() in {'.xlsx', '.xls'}:
            sheet_names = excel_sheet_names(name, content)
            if not sheet_names:
                raise ValueError('The workbook contains no worksheets.')
            selected_sheet = sheet_names[0]
        frame = read_dataset(name, content, selected_sheet)
    except Exception as exc: raise HTTPException(400, f'Could not read dataset: {exc}') from exc
    if frame.empty and len(frame.columns) == 0: raise HTTPException(400, 'The uploaded dataset is empty.')
    profile_data = profile(frame)
    dataset_id = uuid4().hex
    dataset_registry.add(dataset_id, frame, name,
                         workbook_content=content if sheet_names else None,
                         sheet_names=sheet_names, selected_sheet=selected_sheet)
    return {'dataset_id':dataset_id,'filename':name,'profile':profile_data,
            'sheet_names':sheet_names,'selected_sheet':selected_sheet}

@app.delete('/api/dataset/{dataset_id}', status_code=204)
def delete_dataset(dataset_id: str):
    if not dataset_registry.delete(dataset_id):
        raise HTTPException(404, 'Dataset not found. Upload it again; datasets are temporary.',
                            headers={'X-Error-Code': 'dataset_not_found'})

@app.get('/api/dataset/{dataset_id}/preview')
def get_preview(dataset_id: str): return preview(get_dataset(dataset_id)['frame'])

@app.get('/api/dataset/{dataset_id}/profile')
def get_profile(dataset_id: str):
    item=get_dataset(dataset_id)
    return {'filename':item['filename'],**profile(item['frame']),
            'sheet_names':item.get('sheet_names', []),
            'selected_sheet':item.get('selected_sheet')}


@app.post('/api/dataset/{dataset_id}/worksheet')
def select_worksheet(dataset_id: str, selection: WorksheetSelection):
    try:
        item = dataset_registry.select_sheet(dataset_id, selection.sheet_name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if item is None:
        raise HTTPException(404, 'Dataset not found. Upload it again; datasets are temporary.',
                            headers={'X-Error-Code': 'dataset_not_found'})
    return {'filename': item['filename'], 'profile': profile(item['frame']),
            'sheet_names': item['sheet_names'], 'selected_sheet': item['selected_sheet']}

@app.get('/api/dataset/{dataset_id}/quality')
def get_quality(dataset_id: str): return quality(get_dataset(dataset_id)['frame'])

@app.get('/api/dataset/{dataset_id}/eda')
def get_eda(dataset_id: str): return analyze(get_dataset(dataset_id)['frame'])

@app.get('/api/dataset/{dataset_id}/columns')
def get_columns(dataset_id: str): return {'columns':profile(get_dataset(dataset_id)['frame'])['column_types']}

@app.get('/api/dataset/{dataset_id}/chart')
def get_chart(dataset_id: str, chart_type: str, x: str|None=None, y: str|None=None,
              columns: str|None=None, aggregation: str='count', group_by: str|None=None):
    try:
        selected_columns = json.loads(columns) if columns else None
        if selected_columns is not None and (not isinstance(selected_columns, list) or any(not isinstance(column, str) for column in selected_columns)):
            raise ValueError('Heatmap columns must be a list of column names.')
        return chart_data(get_dataset(dataset_id)['frame'], chart_type, x, y, selected_columns,
                          aggregation, group_by)
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc

@app.get('/api/ai/status')
def ai_status(): return ai_client.status()


@app.post('/api/dataset/{dataset_id}/ask')
def ask_dataset(dataset_id: str, request: AIQuestion):
    # One snapshot for the whole question, even if the worksheet changes meanwhile.
    entry = get_dataset(dataset_id)
    if request.expected_sheet is not None and request.expected_sheet != entry['selected_sheet']:
        raise _ai_http_error(409, 'worksheet_changed', 'The active worksheet has changed. Reload it and ask again.')
    if not ai_slots.acquire(blocking=False):
        raise _ai_http_error(429, 'ai_busy', 'Several questions are already being answered. Try again shortly.')
    try:
        return ai_chat.answer_question(entry, request.question, [item.model_dump() for item in request.history])
    except ai_client.AIError as exc:
        logger.warning('AI question failed: %s', exc.code)
        raise _ai_http_error(exc.status, exc.code, exc.message) from None
    except Exception as exc:
        # Log only the type: the message may contain dataset values. Raising an
        # HTTPException also keeps the CORS headers, unlike an unhandled error.
        logger.error('AI question failed: %s', type(exc).__name__)
        raise _ai_http_error(*ai_client.ERRORS['internal']) from None
    finally:
        ai_slots.release()


@app.get('/api/dataset/{dataset_id}/export')
def export(dataset_id: str):
    item=get_dataset(dataset_id)
    report = {'filename':item['filename'],'profile':profile(item['frame']),
              'quality':quality(item['frame']),'eda':analyze(item['frame'])}
    return Response(content=json.dumps(report, indent=2, ensure_ascii=False),
                    media_type='application/json',
                    headers={'Content-Disposition':'attachment; filename="datapilot-report.json"'})
