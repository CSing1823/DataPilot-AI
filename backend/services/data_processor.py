"""Safe parsing helpers for supported tabular uploads."""
from io import BytesIO
import pandas as pd

MAX_ROWS = 250_000
MAX_COLUMNS = 300

def _normalize_column_names(columns) -> list[str]:
    """Return trimmed, non-empty, unique column names in input order."""
    used, next_suffix, names = set(), {}, []
    for index, name in enumerate(columns):
        try:
            missing = bool(pd.isna(name))
        except (TypeError, ValueError):
            missing = False
        base = '' if missing else str(name).strip()
        base = base or f'column_{index + 1}'
        candidate = base
        suffix = next_suffix.get(base, 2)
        while candidate in used:
            candidate = f'{base}_{suffix}'
            suffix += 1
        used.add(candidate)
        names.append(candidate)
        next_suffix[base] = suffix
    return names

def excel_sheet_names(filename: str, content: bytes) -> list[str]:
    """Return worksheet names in workbook order without combining worksheets."""
    lower = filename.lower()
    if not lower.endswith(('.xlsx', '.xls')):
        return []
    stream = BytesIO(content)
    engine = 'openpyxl' if lower.endswith('.xlsx') else 'xlrd'
    with pd.ExcelFile(stream, engine=engine) as workbook:
        return list(workbook.sheet_names)


def read_dataset(filename: str, content: bytes, sheet_name: str | None = None) -> pd.DataFrame:
    """Read supported data formats without executing file contents."""
    lower = filename.lower()
    stream = BytesIO(content)
    if lower.endswith('.csv'):
        # Let pandas infer common encodings while preserving a useful parse error.
        try:
            frame = pd.read_csv(stream, low_memory=False)
        except UnicodeDecodeError:
            stream.seek(0)
            frame = pd.read_csv(stream, encoding='latin-1', low_memory=False)
    elif lower.endswith(('.xlsx', '.xls')):
        frame = pd.read_excel(stream, sheet_name=sheet_name or 0,
                              engine='openpyxl' if lower.endswith('.xlsx') else 'xlrd')
    else:
        raise ValueError('Unsupported file type. Upload CSV, XLSX, or XLS.')
    if len(frame) > MAX_ROWS or len(frame.columns) > MAX_COLUMNS:
        raise ValueError(f'Dataset exceeds the processing limit ({MAX_ROWS:,} rows and {MAX_COLUMNS} columns).')
    # Keep names unique while preserving the input order, including when a
    # generated suffix collides with a name that appears later in the input.
    frame.columns = _normalize_column_names(frame.columns)
    return frame

def json_value(value):
    """Convert pandas/numpy values to JSON-safe primitives."""
    if pd.isna(value):
        return None
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if hasattr(value, 'item'):
        return value.item()
    return value
