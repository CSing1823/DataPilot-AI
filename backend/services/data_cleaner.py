"""Non-destructive data quality checks and cleaning recommendations."""
import pandas as pd

def quality(df):
    rows = []
    total = max(len(df), 1)
    for col in df.columns:
        s = df[col]
        missing = int(s.isna().sum())
        nonempty = s.dropna()
        numeric_like = (s.dtype.kind not in 'iuf' and len(nonempty) > 0 and
                        pd.to_numeric(nonempty.astype(str).str.replace(',', '', regex=False), errors='coerce').notna().mean() >= .85)
        rows.append({'column': str(col), 'missing': missing, 'missing_percent': round(missing / total * 100, 2),
                     'constant': bool(s.nunique(dropna=False) <= 1), 'dtype': str(s.dtype),
                     'suspicious_type': bool(numeric_like)})
    recs = []
    if df.duplicated().any(): recs.append({'title': 'Review duplicate records', 'detail': f'{int(df.duplicated().sum()):,} duplicate rows detected. Remove them only if they are not meaningful.'})
    for row in rows:
        col = row['column']
        if row['missing']:
            strategy = 'median or mean' if df[col].dtype.kind in 'iuf' else 'most frequent value'
            recs.append({'title': f'Consider filling {col}', 'detail': f'{row["missing"]:,} missing values ({row["missing_percent"]}%). A {strategy} may be suitable.'})
        if row['missing_percent'] >= 50:
            recs.append({'title': f'Review {col}', 'detail': 'At least half the values are missing; consider whether this column is useful.'})
        if row['constant'] and len(df.columns) > 1:
            recs.append({'title': f'Review constant column {col}', 'detail': 'This column has one distinct value and may not help analysis.'})
        if row['suspicious_type']:
            recs.append({'title': f'Check the type of {col}', 'detail': 'Values look mostly numeric but are stored as text. Review formatting before converting the column.'})
    return {'columns': rows, 'duplicate_rows': int(df.duplicated().sum()), 'recommendations': recs}
