"""Statistical summaries and chart data for datasets."""
import numpy as np
import pandas as pd
from .data_profiler import column_types
from .data_processor import json_value


def analyze(df):
    types, numeric, categorical, dates = column_types(df), {}, {}, {}
    for col, kind in types.items():
        s = df[col].dropna()
        if kind == 'numerical' and len(s):
            numeric[col] = {k: json_value(v) for k, v in {
                'count': s.count(), 'mean': s.mean(), 'median': s.median(),
                'mode': s.mode().iloc[0] if not s.mode().empty else None,
                'min': s.min(), 'max': s.max(), 'std': s.std(),
                'q1': s.quantile(.25), 'q3': s.quantile(.75)
            }.items()}
        elif kind == 'categorical':
            counts = s.astype(str).value_counts().head(20)
            categorical[col] = {
                'unique': int(s.nunique()),
                'top': str(counts.index[0]) if len(counts) else None,
                'frequencies': [{'value': str(k), 'count': int(v)} for k, v in counts.items()]
            }
        elif kind == 'date' and len(s):
            parsed = pd.to_datetime(s, errors='coerce', format='mixed').dropna()
            if len(parsed):
                dates[col] = {
                    'earliest': parsed.min().isoformat(), 'latest': parsed.max().isoformat(),
                    'range_days': int((parsed.max() - parsed.min()).days)
                }
    numeric_columns = [col for col, kind in types.items() if kind == 'numerical']
    corr = df[numeric_columns].corr().replace({np.nan: None}).to_dict() if numeric_columns else {}
    return {'numerical': numeric, 'categorical': categorical, 'dates': dates, 'correlation': corr}


AGGREGATIONS = {'sum': 'sum', 'average': 'mean', 'count': 'count', 'min': 'min', 'max': 'max'}


def _labels(series):
    return series.fillna('(missing)').astype(str)


def _grouped_values(df, x, y, aggregation, group_by=None):
    """Return category labels and one aggregate series per optional group."""
    work = pd.DataFrame({'_x': _labels(df[x])})
    if y:
        work['_y'] = df[y]
    if group_by:
        work['_group'] = _labels(df[group_by])
    if aggregation == 'count':
        values = work.groupby('_x', sort=False, dropna=False)['_y'].count() if y else work['_x'].value_counts(sort=False)
        if not y:
            values = values.reindex(pd.unique(work['_x']))
        labels = list(values.index)
        if group_by:
            groups = list(pd.unique(work['_group']))[:20]
            traces = []
            for group in groups:
                subset = work[work['_group'] == group]
                counts = subset.groupby('_x', sort=False, dropna=False)['_y'].count() if y else subset['_x'].value_counts(sort=False)
                traces.append((group, [int(counts.get(label, 0)) for label in labels]))
            return labels, traces
        return labels, [(None, [int(values.get(label, 0)) for label in labels])]

    grouped = work.groupby(['_x', '_group'] if group_by else '_x', sort=False, dropna=False)['_y']
    values = getattr(grouped, AGGREGATIONS[aggregation])()
    if group_by:
        labels = list(pd.unique(work['_x']))
        groups = list(pd.unique(work['_group']))[:20]
        traces = []
        for group in groups:
            by_x = values.xs(group, level='_group') if group in values.index.get_level_values('_group') else pd.Series(dtype=float)
            traces.append((group, [json_value(by_x.get(label)) if label in by_x.index else None for label in labels]))
        return labels, traces
    return list(values.index), [(None, [json_value(value) for value in values.values])]


def _limit_chart_categories(df, x, y=None, aggregation='count', limit=30):
    """Keep the highest-valued categories and relabel the remaining rows as other."""
    labels = _labels(df[x])
    counts = labels.value_counts()
    if len(counts) <= limit:
        return df
    ranking = counts
    if aggregation != 'count':
        grouped = df[y].groupby(labels, sort=False)
        ranking = getattr(grouped, AGGREGATIONS[aggregation])().sort_values(ascending=False, kind='stable')
    top_labels = set(ranking.head(limit - 1).index)
    other_label = '(other)'
    suffix = 2
    while other_label in counts.index:
        other_label = f'(other {suffix})'
        suffix += 1
    limited = df.copy()
    limited[x] = labels.where(labels.isin(top_labels), other_label)
    return limited


def chart_data(df, kind, x=None, y=None, columns=None, aggregation='count', group_by=None):
    if kind not in {'histogram', 'box', 'bar', 'scatter', 'line', 'heatmap', 'pie'}:
        raise ValueError('Unsupported chart type.')
    types = column_types(df)
    if aggregation not in AGGREGATIONS:
        raise ValueError('Choose a supported aggregation: SUM, AVERAGE, COUNT, MIN, or MAX.')
    if kind == 'heatmap':
        eligible = [col for col, col_type in types.items() if col_type == 'numerical']
        cols = list(columns) if columns is not None else eligible
        if len(cols) != len(set(cols)):
            raise ValueError('Choose each heatmap column only once.')
        if any(col not in eligible for col in cols):
            raise ValueError('Correlation heatmaps can use numerical measurement columns only; identifiers are excluded.')
        if len(cols) < 2:
            raise ValueError('A correlation heatmap requires at least two numerical columns; identifier fields are excluded.')
        corr = df[cols].corr().fillna(0)
        return {'data': [{'x': cols, 'y': cols, 'z': corr.values.tolist(), 'type': 'heatmap', 'colorscale': 'Viridis'}],
                'layout': {'title': 'Correlation heatmap', 'xaxis': {'title': 'Numerical columns', 'automargin': True}, 'yaxis': {'title': 'Numerical columns', 'automargin': True}}}
    if x not in df.columns:
        raise ValueError('Select a valid X column.')

    categorical = {'categorical', 'identifier'}
    if kind in {'bar', 'pie'}:
        if types.get(x) not in categorical:
            raise ValueError(f'{kind.title()} charts require a categorical or identifier X field.')
        if group_by and (group_by not in df.columns or types.get(group_by) not in categorical):
            raise ValueError('Color / Group By must be a categorical or identifier field.')
        if group_by == x:
            raise ValueError('Color / Group By must be a different field from X.')
        if y:
            if y not in df.columns or types.get(y) != 'numerical':
                raise ValueError('Choose a numerical measurement for Y; categorical fields cannot be aggregated as measures.')
        if aggregation != 'count' and not y:
            raise ValueError('SUM, AVERAGE, MIN, and MAX require a numerical Y measurement.')
        chart_frame = _limit_chart_categories(df, x, y, aggregation)
        labels, grouped = _grouped_values(chart_frame, x, y, aggregation, group_by)
        if kind == 'pie':
            if group_by:
                raise ValueError('Pie charts do not support Color / Group By; choose one category and measure.')
            return {'data': [{'labels': labels, 'values': grouped[0][1], 'type': 'pie', 'hole': 0.35}],
                    'layout': {'title': f'{aggregation.title()} by {x}'}}
        traces = [{'x': labels, 'y': values, 'type': 'bar', 'name': group or aggregation.title()}
                  for group, values in grouped]
        layout = {'title': f'{aggregation.title()} of {y or x} by {x}',
                  'xaxis': {'title': x, 'automargin': True, 'tickangle': -30},
                  'yaxis': {'title': f'{aggregation.title()} {y}' if y and aggregation != 'count' else 'Count', 'automargin': True},
                  'barmode': 'group' if group_by else 'relative'}
        return {'data': traces, 'layout': layout}

    if group_by and (group_by not in df.columns or types.get(group_by) not in categorical):
        raise ValueError('Color / Group By must be a categorical or identifier field.')
    if kind == 'histogram':
        if types.get(x) != 'numerical':
            raise ValueError('Histogram requires one numerical field. Identifier fields are not measurements.')
        if group_by:
            groups = _labels(df[group_by])
            traces = [{'x': df.loc[groups == group, x].dropna().tolist(), 'type': 'histogram', 'name': group}
                      for group in groups.value_counts().head(20).index]
        else:
            traces = [{'x': df[x].dropna().tolist(), 'type': 'histogram'}]
        return {'data': traces, 'layout': {'title': f'Distribution of {x}', 'barmode': 'overlay',
                'xaxis': {'title': x, 'automargin': True}, 'yaxis': {'title': 'Frequency', 'automargin': True}}}
    if kind == 'box':
        group_by = group_by or y  # Preserve the existing optional box grouping parameter.
        if types.get(x) != 'numerical':
            raise ValueError('Box plot requires a numerical measurement field.')
        if group_by and (group_by not in df.columns or types.get(group_by) not in categorical):
            raise ValueError('Box plot grouping must be a categorical or identifier field.')
        if group_by:
            groups = _labels(df[group_by])
            traces = [{'y': df.loc[groups == label, x].dropna().tolist(), 'name': label,
                       'type': 'box'} for label in groups.value_counts().head(20).index]
            return {'data': traces, 'layout': {'title': f'{x} by {group_by}', 'xaxis': {'title': group_by, 'automargin': True}, 'yaxis': {'title': x, 'automargin': True}}}
        return {'data': [{'y': df[x].dropna().tolist(), 'type': 'box'}],
                'layout': {'title': f'Distribution of {x}', 'xaxis': {'title': 'Values', 'automargin': True}, 'yaxis': {'title': x, 'automargin': True}}}
    if y not in df.columns:
        raise ValueError('Select a valid Y column.')
    if types.get(y) != 'numerical':
        raise ValueError(f'{kind.title()} requires a numerical measurement Y field; identifiers are excluded.')
    if kind == 'scatter' and types.get(x) != 'numerical':
        raise ValueError('Scatter plot requires numerical measurement X and Y fields.')
    if kind == 'line' and types.get(x) != 'date':
        raise ValueError('Line chart requires a date/time X field and a numerical Y field.')
    data = df[[x, y] + ([group_by] if group_by else [])].dropna(subset=[x, y]).head(5000)
    if kind == 'line':
        data = data.assign(**{x: pd.to_datetime(data[x], errors='coerce', format='mixed')}).dropna(subset=[x]).sort_values(x)
    if group_by:
        traces = []
        groups = _labels(data[group_by])
        for group in groups.value_counts().head(20).index:
            subset = data.loc[groups == group]
            traces.append({'x': [json_value(value) for value in subset[x]],
                           'y': [json_value(value) for value in subset[y]],
                           'type': 'scatter', 'mode': 'lines' if kind == 'line' else 'markers', 'name': group})
    else:
        traces = [{'x': [json_value(value) for value in data[x]],
                   'y': [json_value(value) for value in data[y]], 'type': 'scatter',
                   'mode': 'lines' if kind == 'line' else 'markers'}]
    return {'data': traces, 'layout': {'title': f'{y} by {x}', 'xaxis': {'title': x, 'automargin': True, 'type': 'date' if kind == 'line' else 'linear'}, 'yaxis': {'title': y, 'automargin': True}}}
