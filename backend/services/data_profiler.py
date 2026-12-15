"""Dataset summary and preview generation."""
import re
import pandas as pd
from .data_processor import json_value

_ID_TOKENS = {
    'id', 'ids', 'uuid', 'guid', 'identifier', 'identifiers', 'key',
    'postal', 'postcode', 'zip', 'zipcode', 'phone', 'telephone', 'ssn',
    'taxid', 'iban', 'latitude_id', 'longitude_id',
}
_NUMBER_ID_PREFIXES = {
    'account', 'customer', 'client', 'transaction', 'order', 'invoice',
    'record', 'row', 'employee', 'product', 'user', 'member', 'ticket',
}

def _identifier_by_name(column):
    tokens = re.sub(r'[^a-z0-9]+', '_', str(column).casefold()).strip('_').split('_')
    if any(token in _ID_TOKENS for token in tokens):
        return True
    return len(tokens) >= 2 and tokens[-1] in {'number', 'no', 'code'} and tokens[0] in _NUMBER_ID_PREFIXES

def _identifier_by_values(series):
    values = series.dropna()
    if len(values) < 20 or values.nunique() / len(values) < .98:
        return False
    if pd.api.types.is_numeric_dtype(values):
        if not pd.api.types.is_integer_dtype(values):
            return False
        ordered = values.to_numpy()
        diffs = ordered[1:] - ordered[:-1]
        # A near-gapless increasing/decreasing sequence is characteristic of a row key.
        return len(diffs) > 0 and (bool((diffs == 1).all()) or bool((diffs == -1).all()))
    text = values.astype(str)
    if text.str.fullmatch(r'\d{4,}').all():
        return True
    if text.str.fullmatch(r'[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}').all():
        return True
    return False

def column_types(df):
    result = {}
    for col in df.columns:
        s = df[col]
        if pd.api.types.is_datetime64_any_dtype(s):
            kind = 'date'
        elif pd.api.types.is_bool_dtype(s):
            # Pandas counts booleans as numeric, but True/False is a category.
            kind = 'categorical'
        elif _identifier_by_name(col) or (pd.api.types.is_numeric_dtype(s) and _identifier_by_values(s)):
            kind = 'identifier'
        elif pd.api.types.is_numeric_dtype(s):
            kind = 'numerical'
        else:
            # Detect date-like text conservatively to avoid misclassifying arbitrary strings.
            parsed = pd.to_datetime(s.dropna().head(100), errors='coerce', format='mixed') if len(s.dropna()) else pd.Series(dtype='datetime64[ns]')
            is_date = len(parsed) >= 3 and parsed.notna().mean() >= .85
            if is_date:
                kind = 'date'
            elif _identifier_by_values(s):
                kind = 'identifier'
            else:
                kind = 'categorical'
        result[str(col)] = kind
    return result

def profile(df):
    types = column_types(df)
    return {
        'rows': int(len(df)), 'columns': int(len(df.columns)),
        'missing_values': int(df.isna().sum().sum()),
        'duplicate_rows': int(df.duplicated().sum()),
        'numerical_columns': [c for c, t in types.items() if t == 'numerical'],
        'categorical_columns': [c for c, t in types.items() if t == 'categorical'],
        'identifier_columns': [c for c, t in types.items() if t == 'identifier'],
        'date_columns': [c for c, t in types.items() if t == 'date'],
        'memory_bytes': int(df.memory_usage(deep=True).sum()),
        'column_types': types,
    }

def preview(df, limit=20):
    return {'columns': [{'name': str(c), 'dtype': str(df[c].dtype)} for c in df.columns],
            'rows': [[json_value(v) for v in row] for row in df.head(limit).itertuples(index=False, name=None)]}
